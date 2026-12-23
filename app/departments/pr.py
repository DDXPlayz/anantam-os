"""PR and publicity: turns verified work into a blog story and a short press note (vision: "Blogs, media,
digital marketing ideas, publicity proposals").

Each evening after a session report is confirmed (or when the founder says "blog" / "pr story"), Claude writes:
  - a blog post (400 to 600 words) about the session, from verified facts only;
  - a press note (under 150 words) an education journalist could use.
Numbers must be verified facts, like every post. The draft goes to the approval desk (an important post, so the
founder approves it). Once approved, it becomes a "do by hand" job with both texts ready to copy, because no
blog or press account is connected: the system never publishes or emails press on its own.

At most one story every few days, so the blog stays worth reading.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from app.core.events import Event
from app.core.facts import ClaimLevel, Fact, Sensitivity
from app.departments.social import grounded, numbers_in
from app.departments.track_record import SUBJECT as PAST
from app.departments.track_record import item_text
from app.gate.outbound import OutboundAction
from app.workflows.approvals import ApprovalDesk, ApprovalRequest
from app.workflows.handoffs import Handoff, HandoffDesk
from app.workflows.lane import ClaudeLane, LaneJob, credit, lane_author

MIN_GAP = timedelta(days=4)
# Numbers that name a place or a class in the founder's own report, never a count of people.
PLACE_NUMBER = re.compile(r"\b(?:sector|block|phase|plot|grade|class|std\.?)\s*(\d{1,3})\b", re.I)
SECTION_RE = re.compile(r"^(TITLE|BLOG|PRESS NOTE):\s*", re.M)

INSTRUCTIONS = """You are the PR writer for {org}. From the verified facts and context below, write:
1. a blog post of 400 to 600 words about {what}, warm and specific, in plain English, for parents,
   teachers and supporters. Tell what the students did and learnt, and why it matters. End with one
   line inviting schools and supporters to get in touch.
2. a press note of at most 150 words that an education journalist could use: what happened, where, why it
   matters, one line about {org}.
Use ONLY numbers listed under "Verified facts" (years are fine). If the context has a TRACK RECORD, one sentence may
mention it as past work, naming the activity next to its number. No children's names. Do not invent quotes,
partners, places or outcomes. Follow the positioning in the context: if the programme isn't final, describe the
mission, not a curriculum.
Format exactly:
TITLE: <blog title, at most 12 words>
BLOG:
<the blog post>
PRESS NOTE:
<the press note>"""


def parse_story(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    marks = list(SECTION_RE.finditer(text or ""))
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        body = text[m.end():end].strip()
        if body:
            out[m.group(1).lower()] = body
    return out


@dataclass
class Story:
    subject: str
    job_id: str | None = None
    request_id: str | None = None
    title: str = ""
    blog: str = ""
    press: str = ""
    status: str = "writing"            # writing, pending, approved, rejected, unusable
    by: str = ""
    at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class PRDepartment:
    def __init__(self, *, lane: ClaudeLane | None, desk: ApprovalDesk, handoffs: HandoffDesk,
                 verified: Callable[[str], list[Fact]], context: Callable[[], str],
                 notify_card: Callable[[ApprovalRequest, list[str]], None],
                 notify_handoff: Callable[..., None], org: str = "Anantam",
                 note: Callable[[str], str] | None = None,
                 cite: Callable[[str, set[int]], tuple[bool, dict[str, ClaimLevel]]] | None = None) -> None:
        self.lane, self.desk, self.handoffs, self.verified, self.context = lane, desk, handoffs, verified, context
        self.notify_card, self.notify_handoff, self.org = notify_card, notify_handoff, org
        self.note = note or (lambda subject: "")    # the founder's own report of the session
        # Backs numbers from past work (the track record); without one, only the session's own numbers pass.
        self.cite = cite or (lambda text, allowed: (grounded(text, allowed), {}))
        self.stories: dict[str, Story] = {}          # subject -> story
        self.recent_subjects: list[str] = []         # confirmed sessions, newest last
        self.errors: list[str] = []
        if lane is not None:
            lane.on_result("pr.story", self.on_result)

    # -- triggers ----------------------------------------------------------------------------------------------
    def on_activity_confirmed(self, e: Event) -> None:
        for subject in e.subjects:
            if subject not in self.recent_subjects:
                self.recent_subjects = (self.recent_subjects + [subject])[-20:]

    def daily(self, now: datetime) -> LaneJob | None:
        """Evening: a story about the latest confirmed session without one, at most every few days. (After the
        day's post work, so the caption comes first.)"""
        if not self._due(now):
            return None
        for subject in reversed(self.recent_subjects):
            if subject not in self.stories:
                return self.request(subject)
        return None

    def _due(self, now: datetime | None = None) -> bool:
        now = now or datetime.now(timezone.utc)
        last = max((datetime.fromisoformat(s.at) for s in self.stories.values()), default=None)
        return last is None or now - last >= MIN_GAP

    def request(self, subject: str) -> LaneJob | None:
        if self.lane is None or (subject in self.stories and self.stories[subject].status != "unusable"):
            return None
        facts = [f for f in self.verified(subject) if f.kind not in ("founder_note", "media_hashes", "consent")]
        if not facts:
            return None
        past = subject.startswith(PAST)
        lines = "\n".join("- " + (item_text(f) if past else f"{f.kind.replace('_', ' ')}: {f.value}") for f in facts)
        note = self.note(subject)
        ctx = (f"SUBJECT: {subject}\nVerified facts:\n{lines}\n"
               f"Founder's report (context only; numbers only if listed above): {note[:600]}\n\n{self.context()}")
        job = self.lane.submit("pr.story", INSTRUCTIONS.format(
            org=self.org, what="this past activity (it happened before: write it as a look back)" if past
            else "this session"), ctx, Sensitivity.INTERNAL)
        self.stories[subject] = Story(subject, job_id=job.id)
        return job

    def ask_past(self, subject: str, title: str) -> str:
        """The founder said "blog: hackathon": a look back at one confirmed past activity."""
        s = self.stories.get(subject)
        if s is not None and s.status != "unusable":
            return f"There is already a story about {title} ({s.status})."
        if self.request(subject) is None:
            return "I can't write that one yet: nothing about it is confirmed for public text."
        return f"On it: Claude is writing a look back at {title}, from your confirmed track record only."

    def ask(self) -> str:
        """The founder said "blog" or "pr story": write one about the latest confirmed session."""
        for subject in reversed(self.recent_subjects):
            s = self.stories.get(subject)
            if s is not None and s.status in ("writing", "pending"):
                state = "being written" if s.status == "writing" else "waiting for your approval"
                return f"A story about that session is already {state}."
            if self.request(subject) is not None:
                return "On it: Claude is writing a blog post and a press note about your latest session."
        return "I need a confirmed session report first, so the story only uses verified facts."

    # -- the lane's answer -------------------------------------------------------------------------------------
    def _allowed(self, subject: str) -> tuple[dict[str, ClaimLevel], set[int]]:
        facts = self.verified(subject)
        claims, allowed = {}, set()
        for f in facts:
            if f.kind.removeprefix("past_") == "participant_count":
                claims[f.id] = ClaimLevel.E1
            allowed |= numbers_in(str(f.value))      # "26 students": numbers the facts state
        allowed |= {int(n) for n in PLACE_NUMBER.findall(self.note(subject))}   # "Sector 15", "grade 8"
        return claims, allowed

    def on_result(self, job: LaneJob) -> None:
        m = re.search(r"^SUBJECT: (\S+)", job.context, re.M)
        story = self.stories.get(m.group(1)) if m else None
        if story is None:
            return
        parts = parse_story(job.result or "")
        claims, allowed = self._allowed(story.subject)
        title, blog, press = parts.get("title", ""), parts.get("blog", ""), parts.get("press note", "")
        if not blog or not press:
            story.status = "unusable"
            self.errors.append(f"pr.story {job.id}: missing BLOG or PRESS NOTE")
            return
        backed, past = self.cite(f"{title}\n{blog}\n{press}", allowed)
        if not backed:
            story.status = "unusable"
            self.errors.append(f"pr.story {job.id}: a number that isn't a verified fact")
            return
        claims.update(past)
        story.title, story.blog, story.press, story.by = title, blog, press, lane_author(job)
        note = credit(job)
        card = (f"Blog story and press note ({len(blog.split())} words): approve and I'll hand you both "
                f"ready to publish.\n\nTITLE: {title}\n\n{blog}\n\nPRESS NOTE:\n{press}"
                + (f"\n\n{note}" if note else ""))
        out = self.desk.submit(OutboundAction("post", "blog", tier=2, fact_claims=claims), card,
                               f"ai:pr ({story.by})")
        if out.request is None:
            story.status = "unusable"
            self.errors.append(f"pr.story {job.id}: the gate refused it: {'; '.join(out.decision.reasons)}")
            return
        story.request_id, story.status = out.request.id, "pending"
        if out.notify:
            self.notify_card(out.request, out.notify)

    def _by_request(self, rid: str | None) -> Story | None:
        return next((s for s in self.stories.values() if s.request_id == rid), None)

    def on_approved(self, e: Event) -> None:
        story = self._by_request(e.payload.get("request"))
        if story is None or story.status != "pending":
            return
        story.status = "approved"
        h = Handoff(title=f"Publish the blog story: {story.title[:60]}",
                    why=(f"Approved by {e.payload.get('by') or 'you'}. No blog or press account is connected, so "
                         "this one is by hand."),
                    steps=["Publish the blog post (website, Medium or LinkedIn article), with 2 or 3 face-safe "
                           "photos from the session.",
                           "Share the press note with education journalists or newsletters you know, with the link.",
                           "Tap Done here."],
                    needs="social.publish_manual", source=f"pr:{story.request_id}",
                    copy=[["Title", story.title], ["Blog post", story.blog], ["Press note", story.press]])
        h, people = self.handoffs.create(h)
        self.notify_handoff(h, people, [])

    def on_rejected(self, e: Event) -> None:
        story = self._by_request(e.payload.get("request"))
        if story is not None:
            story.status = "rejected"

    def summary(self) -> str:
        if not self.stories:
            return "PR: no stories yet. One is written after a confirmed session report, or say 'blog'."
        counts: dict[str, int] = {}
        for s in self.stories.values():
            counts[s.status] = counts.get(s.status, 0) + 1
        return "PR stories: " + ", ".join(f"{n} {k}" for k, n in sorted(counts.items())) + "."
