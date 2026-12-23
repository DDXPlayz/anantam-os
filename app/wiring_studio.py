"""The social studio inside the organisation: the photo library, the drafts and their way to the approval desk.

Settings (.env): PHOTO_LIBRARY_DIR where photos are kept (default: photos, next to the database), PHOTO_INBOX_DIRS
extra folders to watch, separated by ";" (a synced Google Drive or OneDrive folder works), SOCIAL_PIPELINE_DIR where
the design pipeline is installed, CLAUDE_DESIGN_MAX_PER_DAY how many AI designs a day (default 2).

Photos and drafts live in the library's own small database, not in the organisation's journal: thousands of rows that
nothing else needs. What crosses over is only what must: finished pictures, approval requests and consent facts.
"""
from __future__ import annotations

import re
import shutil
from collections.abc import Callable
from datetime import datetime, time, timezone
from pathlib import Path

from app.core.events import Event
from app.core.facts import Fact, Sensitivity
from app.gate.outbound import OutboundAction
from app.media.cover import BrandKit
from app.router.policy import CallResult, Priority
from app.studio.intake import Intake
from app.studio.library import Library
from app.studio.picker import cleared_by, consent_key
from app.studio.pipeline import Pipeline
from app.studio.service import Studio, StudioError
from app.studio.vision import Vision
from app.wiring_consent import apply_consents
from app.workflows.approvals import ApprovalStatus
from app.workflows.scheduler import Job

LANE_KIND = "social.studio"
IN_FLIGHT = ("pending", "approved")


class StudioDesk:
    """What the studio does with the rest of the organisation. Every method here runs on the organisation's thread."""

    def __init__(self, org, env: dict[str, str]) -> None:
        self.org = org
        base = Path(env.get("AOS_DB_PATH") or "data/aos.db").parent
        self.lib = Library(env.get("PHOTO_LIBRARY_DIR") or base / "photos")
        inboxes = [Path(p.strip()) for p in (env.get("PHOTO_INBOX_DIRS") or "").split(";") if p.strip()]
        self.vision = Vision(org.router)
        self.on_org: Callable[[Callable], object] = lambda fn: fn()      # create_app sends these to its worker thread
        self.changed: Callable[[], None] = lambda: None                   # create_app moves the page's live pulse
        self.intake = Intake(self.lib, vision=self.vision, timezone_name=org.settings.timezone, inboxes=inboxes,
                             activities=lambda: list(org.dispatcher.activities),
                             on_settled=lambda s: self.on_org(lambda: self.settled(s)))
        self.people = self.intake.people
        self.pipeline = Pipeline(env.get("SOCIAL_PIPELINE_DIR") or base / "social-pipeline",
                                 name=org.settings.org_name, about=org.settings.about)
        self.design_cap = _whole(env.get("CLAUDE_DESIGN_MAX_PER_DAY"), 2)
        self.studio = Studio(
            self.lib, self.pipeline, name=org.settings.org_name, about=org.settings.about,
            hashtags=org.settings.hashtags, ask=self.ask, consents=lambda: dict(org.gate.consents),
            allowed=org.track_record.cite, rules=org.social.prompt_for, kit=BrandKit.from_env(env),
            retired=[n.strip() for n in (env.get("ORG_RETIRED_NAMES") or "").split(",") if n.strip()],
            on_change=lambda: self.changed(),
            on_words_wanted=lambda d, s, u: self.on_org(lambda: self.ask_claude(d, s, u)))
        org.lane.on_result(LANE_KIND, self.on_claude)
        org.events.subscribe("approval.approved", self.on_approved)
        org.events.subscribe("approval.changes_requested", self.on_changes)
        org.events.subscribe("consent.withdrawn", lambda e: self.recheck())       # said in chat
        org.scheduler.add(Job("photo_library_tidy", time(3, 40), lambda now: self.intake.daily(now)))

    # -- words ----------
    def ask(self, system: str, user: str) -> tuple[str, str] | None:
        """The quick first version, from a free model. Runs on the studio's own thread."""
        if self.org.router is None:
            return None
        res = self.org.router.call("draft", Sensitivity.INTERNAL, {"messages": [
            {"role": "system", "content": system}, {"role": "user", "content": user}], "max_tokens": 900},
            priority=Priority.INTERACTIVE)
        if isinstance(res, CallResult) and isinstance(res.output, str):
            return res.output, "Claude" if res.route.startswith("claude") else f"a free model ({res.model})"
        return None

    def ask_claude(self, draft: dict | None, system: str, user: str) -> None:
        """Posts are Claude's to write (CLAUDE.md): it improves the quick version when the Claude lane is on."""
        if self.org.social.lane is None or draft is None:
            return
        self.org.lane.submit(LANE_KIND, system, f"DRAFT: {draft['id']}\n\n{user}", Sensitivity.INTERNAL)
        self.org.save_state()

    def on_claude(self, job) -> None:
        m = re.search(r"^DRAFT: (\w+)", job.context, re.M)
        if m:
            by = "Claude" if job.done_by in ("", None, "claude") else "a free model"
            self.studio.better_words(m.group(1), job.result or "", by)

    # -- to the desk and back ----------
    def request_of(self, d: dict):
        """The newest request for these pictures: a caption rewritten after "Change" comes back as a new request."""
        first = self.org.desk.requests.get(d["request"]) if d["request"] else None
        if first is None:
            return None
        return max((r for r in self.org.desk.requests.values() if d["media"] and r.media == d["media"]),
                   key=lambda r: r.created_at, default=first)

    def submit(self, person: str, did: str) -> str:
        org, d = self.org, self.studio.draft(did)
        if d is None or d["status"] != "ready" or not d["boards"]:
            raise StudioError("It isn't ready yet.")
        now = self.request_of(d)
        if now is not None and now.status.value in IN_FLIGHT:
            raise StudioError("It has already been sent for approval.")
        if not d["caption"]:
            raise StudioError("Write a caption first.")
        fix = [c["says"] for c in d["checks"] if c["level"] == "fix" and c["about"] == "words"]
        if fix:
            raise StudioError(fix[0])
        if not self.permitted(d):
            self.studio.redraw(did)
            raise StudioError("A permission for faces changed since this was drawn. It is being drawn again.")
        when = datetime.fromisoformat(d["post_at"]) if d["post_at"] else None
        if when is not None and when <= datetime.now(timezone.utc):
            raise StudioError("The time you picked has passed. Pick another, or clear it.")
        media = self._adopt(d)
        self.studio.patch(did, media=media)                  # first: a standing approval can answer inside submit
        ok, claims = self.studio.backed(d, d["headline"], d["second"], d["detail"], d["caption"])
        org.planner.upcoming = when                          # a standing approval keeps the time a person picked
        try:                                                 # faces showing is the founder's call, never a routine one
            res = org.desk.submit(OutboundAction("post", d["channel"], tier=3 if d["faces"] else 2,
                                                 fact_claims=claims if ok else {}, people_in_media=d["faces"]),
                                  f"{self._header(d, when)}\n\n{d['caption']}", f"studio:{person}", media=media)
        finally:
            org.planner.upcoming = None
        if res.request is None:
            for m in media:
                self._forget_media(m)
            self.studio.patch(did, media=[])
            raise StudioError("The safety check stopped it: " + "; ".join(res.decision.reasons))
        held = org.planner.schedule.get(res.request.id)
        if when is not None and (held is None or datetime.fromisoformat(held) < when):
            org.planner.schedule[res.request.id] = when.isoformat()
        self.studio.patch(did, request=res.request.id)
        org.notify_card(res.request, res.notify)
        org.save_state()
        return "Sent for approval. Nothing is posted until someone approves it."

    @staticmethod
    def _header(d: dict, when: datetime | None) -> str:
        if when is not None:
            return f"Planned for {when.isoformat()[:16].replace('T', ' ')} UTC: {d['headline']}"
        if d["kind"] == "reel":
            return f"Reel draft: {d['headline']}"
        n = len(d["boards"])
        return f"Photo dump: {n} picture{'s' if n != 1 else ''}, {d['headline']}"

    def _adopt(self, d: dict) -> list[str]:
        """Copy the finished pictures into the organisation's media, where the publisher and chat cards look."""
        store, out = self.org.media, []
        folder = Path(store.root) / "safe"
        folder.mkdir(parents=True, exist_ok=True)
        files = [d["video"]] if d["video"] else d["boards"]
        for i, rel in enumerate(files, 1):
            src = self.studio.boards / rel
            dst = folder / f"studio-{d['id']}-{d['rev']}-{i}{src.suffix}"
            shutil.copyfile(src, dst)
            asset = store.add_reel(str(dst), None) if src.suffix == ".mp4" else store.add_cover(str(dst), None)
            out.append(asset.id)
        return out

    def _forget_media(self, mid: str) -> None:
        asset = self.org.media.assets.pop(mid, None)
        if asset is not None:
            Path(asset.path).unlink(missing_ok=True)
            if self.org.journal is not None:
                self.org.journal.delete_record("media", mid)

    def permitted(self, d: dict) -> bool:
        return all("social" in getattr(self.org.gate.consents.get(k), "scopes", ()) for k in d["faces"])

    def withdraw(self, person: str, d: dict, why: str, *, blocked: bool = False) -> bool:
        """Take a draft back from the desk before it is posted. False when it has already gone out."""
        r = self.request_of(d)
        if r is None:
            return True
        if r.id in self.org.publisher.published:
            return False
        if r.status.value in IN_FLIGHT:
            r.status = ApprovalStatus.BLOCKED if blocked else ApprovalStatus.REJECTED
            r.decided_by, r.note = person, why
            self.org.audit.record(person, "approval.withdrawn", r.id, r.status.value, why)
        self.org.planner.schedule.pop(r.id, None)
        return True

    def take_back(self, person: str, did: str) -> dict:
        d = self.studio.draft(did)
        if d is None:
            raise StudioError("That draft is gone.")
        r = self.request_of(d)
        if r is not None and r.status is ApprovalStatus.APPROVED and not self.org.access.can(person, r.needs):
            raise StudioError("It has been approved. Someone who can approve posts has to take it back.")
        if not self.withdraw(person, d, "taken back to the studio"):
            raise StudioError("It has already gone out.")
        for m in d["media"]:
            self._forget_media(m)
        d = self.studio.patch(did, request="", media=[])
        self.org.save_state()
        return d

    def delete(self, person: str, did: str) -> None:
        d = self.studio.draft(did)
        if d is None:
            return
        r = self.request_of(d)
        if r is not None and r.id not in self.org.publisher.published:
            self.take_back(person, did)
        self.studio.delete(did)

    def stage(self, d: dict) -> dict:
        """Where a draft is, for the page: {"stage", "note", "by", "request", "can_edit"}."""
        r = self.request_of(d)
        if r is None:
            return {"stage": d["status"], "note": d["problem"], "by": "", "request": "", "can_edit": True}
        out = {"note": r.note or "", "by": r.decided_by or "", "request": r.id, "can_edit": False}
        published = self.org.publisher.published.get(r.id)
        if published is not None:
            job = published == "manual"
            return dict(out, stage="to post" if job else "posted",
                        note="Approved. Posting it is a job in the job list until an account is connected."
                        if job else "")
        if r.status is ApprovalStatus.PENDING:
            return dict(out, stage="waiting")
        if r.status is ApprovalStatus.APPROVED:
            return dict(out, stage="planned" if self.org.planner.schedule.get(r.id) else "approved")
        return dict(out, stage={"rejected": "rejected", "changes_requested": "changes"}.get(r.status.value, "blocked"),
                    can_edit=True)

    def _draft_for(self, rid: str | None) -> dict | None:
        r = self.org.desk.requests.get(rid or "")
        if r is None or not r.media:
            return None
        return next((d for d in self.studio.drafts() if d["media"] == r.media), None)

    def on_approved(self, e) -> None:
        d = self._draft_for(e.payload.get("request"))
        if d is None:
            return
        for pid in d["photos"]:
            p = self.lib.photo(pid)
            if p is not None:
                self.lib.update(pid, used=p["used"] + 1)
        self._learn(d, "approved", str(e.payload.get("note") or ""))

    def on_changes(self, e) -> None:
        d = self._draft_for(e.payload.get("request"))
        if d is not None and e.payload.get("note"):
            self._learn(d, "needs changes", str(e.payload["note"]))

    def _learn(self, d: dict, verdict: str, words: str) -> None:
        """Into the pipeline's own feedback log, so its next design knows. Quick, local, and never blocks a post."""
        if self.pipeline.installed and d["made_with"] not in ("", "plain"):
            self.pipeline.feedback(f"{d['at'][:10]}-{d['id']} ({d['made_with']})", verdict,
                                   words or f"({verdict} with the button, no words)")

    # -- AI designs share the founder's plan, so they are counted ----------
    def designs_left(self) -> int:
        got = self.lib.setting("designs", {}) or {}
        today = datetime.now(timezone.utc).date().isoformat()
        return max(0, self.design_cap - (got.get("n", 0) if got.get("day") == today else 0))

    def redesign(self, did: str) -> dict:
        d = self.studio.draft(did)
        if d is not None and not self.stage(d)["can_edit"]:
            raise StudioError("Take it back from approval first.")
        left = self.designs_left()
        if not left:
            raise StudioError(f"The AI designer has made its {self.design_cap} for today. It shares your Claude "
                              "limits.")
        out = self.studio.redesign(did)
        self.lib.set_setting("designs", {"day": datetime.now(timezone.utc).date().isoformat(),
                                         "n": self.design_cap - left + 1})
        return out

    # -- permission to show faces ----------
    def _subject(self, *, event: str = "", photo: str = "") -> str:
        if photo:
            if self.lib.photo(photo) is None:
                raise StudioError("That photo isn't in the library.")
            return f"activity:photo-{photo}"
        ev = self.lib.event(event)
        if ev is None:
            raise StudioError("That event isn't in the library.")
        return "activity:" + consent_key(ev).split(":", 1)[1]

    def allow_faces(self, person: str, scopes: list[str], *, event: str = "", photo: str = "") -> None:
        subject = self._subject(event=event, photo=photo)
        scopes = sorted(set(scopes) & {"social", "website", "press"})
        if not scopes:
            raise StudioError("Say where the forms allow it: social, website or press.")
        basis = "signed guardian forms (or the adult's own permission) held by the team"
        f = self.org.facts.add(Fact(subject=subject, kind="consent", value={"scopes": scopes, "basis": basis},
                                    source=f"studio:{person}", writer=person, sensitivity=Sensitivity.PARTICIPANT))
        self.org.facts.verify(f.id, by=person, human=True)
        self._consent_changed(person)
        self.org.events.publish(Event(type="consent.recorded", source="studio", subjects=(subject,),
                                      payload={"scopes": scopes}))
        key = "class:" + subject.split(":", 1)[1]
        for d in self.studio.using(event=event, photo=photo):          # not sent yet: draw it with the faces showing
            if self.stage(d)["can_edit"] and d["status"] == "ready" and d["blurred"] and key not in d["faces"]:
                self.studio.redraw(d["id"])

    def withdraw_faces(self, person: str, *, event: str = "", photo: str = "") -> dict:
        f = self.org.facts.current(self._subject(event=event, photo=photo), "consent")
        if f is None:
            raise StudioError("No permission is recorded there.")
        self.org.facts.retract(f.id, person)
        return self._consent_changed(person)

    def _consent_changed(self, person: str) -> dict:
        apply_consents(self.org)
        return self.recheck(person)

    def recheck(self, person: str = "policy") -> dict:
        """Pull back anything not yet posted whose permission has gone. Posted ones are reported, not hidden."""
        out = {"pulled_back": 0, "already_posted": 0}
        for d in self.studio.drafts():
            if not d["faces"] or self.permitted(d):
                continue
            if self.withdraw(person, d, "permission to show faces was withdrawn", blocked=True):
                for m in d["media"]:
                    self._forget_media(m)
                self.studio.redraw(d["id"])
                out["pulled_back"] += 1
            else:
                out["already_posted"] += 1
        self.org.save_state()
        return out

    def erase(self, person: str, pid: str) -> dict:
        """A photo is deleted for good, and every unposted picture showing it with it."""
        out = {"pulled_back": 0, "already_posted": 0}
        for d in self.studio.using(photo=pid):
            if self.withdraw(person, d, "a photo in it was deleted", blocked=True):
                for m in d["media"]:
                    self._forget_media(m)
                self.studio.drop_photo(d, pid)
                out["pulled_back"] += 1
            else:
                out["already_posted"] += 1
        self.lib.erase(pid)
        self.org.audit.record(person, "photo.erased", pid, "deleted", "")
        self.org.save_state()
        return out

    def faces_of(self, p: dict) -> str:
        """none, hidden (blurred on every post) or allowed (a permission covers it)."""
        if not p["faces"]:
            return "none"
        return "allowed" if cleared_by(p, self.lib.event(p["event"]), self.org.gate.consents) else "hidden"

    # -- a drop has been sorted ----------
    def settled(self, s: dict) -> None:
        if s["total"] < 5 or not s["by"]:
            return
        said = f"Your {s['total']} photos are sorted: {s['kept']} kept, {s['discarded']} set aside"
        said += f", {s['check']} for you to look at." if s["check"] else "."
        if s["failed"]:
            said += f" {s['failed']} could not be opened."
        self.org.message(s["by"], said + " They are in the Social Studio, under Photos.")
        self.org.deliver()

    # -- life ----------
    def start(self) -> None:
        self.intake.start()
        self.studio.start()

    def stop(self) -> None:
        self.intake.stop()
        self.studio.stop()


def _whole(text: str | None, default: int) -> int:
    try:
        return max(0, int(text)) if text else default
    except ValueError:
        return default


def attach_studio(org, env: dict[str, str]) -> None:
    """Only where there is somewhere to keep photos: a server with a database, or a folder set by hand."""
    org.studio = None
    if not (env.get("AOS_DB_PATH") or env.get("PHOTO_LIBRARY_DIR")):
        return
    org.studio = StudioDesk(org, env)

    def handler(person: str, msg, text: str) -> str | None:
        if text.lower().strip(" ?.") not in ("photos", "photo library", "how are the photos going"):
            return None
        if not org.access.can(person, "posts.view"):
            return None
        p = org.studio.intake.progress()
        c = p["counts"]
        said = f"{c['kept']} photos in the library, {c['check']} for you to look at."
        return said + (f" {c['waiting']} still to be looked at." if c["waiting"] else " Nothing is waiting.")
    org.dispatcher.handlers.append(handler)

