"""Social / PR department: turns a confirmed activity into a post draft and asks for approval.

Rules:
  - Only verified facts may appear as claims. Every number in the draft must be one of them
    (or a year); otherwise the model's draft is thrown away and the template is used.
  - Children's data is never sent: participant-class facts are left out of the prompt.
  - The draft goes to the approval desk, which runs the gate before anyone is asked.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from app.config import Settings, settings
from app.core.events import Event
from app.core.facts import ClaimLevel, Fact, FactStore, Sensitivity, Status
from app.gate.outbound import OutboundAction
from app.plain import posts
from app.router.policy import CallResult, Priority, Router
from app.workflows.approvals import ApprovalDesk, ApprovalRequest, SubmitOutcome

NUMBER = re.compile(r"(?<![#\w])\d[\d,]*(?![dD]\b)")      # "3D printing" states no number

SYSTEM_PROMPT = """You write Instagram captions for {org}, {about}.
Voice: warm, specific, proud of the students, never pitying. Plain English; one short Hindi line is welcome.
Hard rules:
- Use ONLY the facts given. Do not invent numbers, names, schools, places, quotes or outcomes.
- Never name or describe an individual child.
- 40 to 110 words, then 2 to 4 hashtags on the last line.
Reply with the caption only."""

LINKEDIN_PROMPT = """You write LinkedIn posts for {org}, {about}.
Audience: CSR teams, educators, partners, funders. Voice: professional, warm, specific; first line is a hook.
Hard rules:
- Use ONLY the facts given. Do not invent numbers, names, schools, places, quotes or outcomes.
- Never name or describe an individual child.
- 80 to 160 words, short paragraphs, end with one line inviting partners to connect, then 3 hashtags.
Reply with the post only."""

X_PROMPT = """You write posts on X for {org}, {about}.
Hard rules: ONLY the facts given; never name a child; under 240 characters including 1-2 hashtags.
Reply with the post only."""

PROMPTS = {"instagram": SYSTEM_PROMPT, "linkedin": LINKEDIN_PROMPT, "x": X_PROMPT}
LIMITS = {"x": 270}

CLAUDE_CAPTION = """Write the social posts for one session of {org}, one version per platform, following each
platform's rules below. Use ONLY the verified facts in the context; never invent numbers, names or outcomes;
never name or describe an individual child. Reply in exactly this format (only the platforms listed):
{sections}

Platform rules:
{rules}"""

SECTION_RE = re.compile(r"^(INSTAGRAM|LINKEDIN|X|COVER):\s*$", re.M)


def parse_sections(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    marks = list(SECTION_RE.finditer(text))
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        body = text[m.end():end].strip()
        if body:
            out[m.group(1).lower()] = body
    return out


@dataclass
class Draft:
    text: str
    fact_claims: dict[str, ClaimLevel] = field(default_factory=dict)
    source: str = "template"
    cover_title: str | None = None


def numbers_in(text: str) -> set[int]:
    return {int(n.replace(",", "")) for n in NUMBER.findall(text)}


def grounded(text: str, allowed: set[int]) -> bool:
    return all(n in allowed or 2000 <= n <= 2099 for n in numbers_in(text))


class SocialDepartment:
    def __init__(self, facts: FactStore, router: Router | None, desk: ApprovalDesk,
                 notify: Callable[[ApprovalRequest, list[str]], None], *,
                 org: str = "Anantam", channel: str = "instagram", brand: Settings = settings) -> None:
        self.facts, self.router, self.desk, self.notify = facts, router, desk, notify
        self.org, self.channel, self.brand = org, channel, brand
        self.log: list[dict] = []
        self.media_for: Callable[[str], list] | None = None     # activity subject -> postable MediaAssets
        self.after_dump: Callable[[str, list, Draft], None] | None = None   # e.g. queue a reel draft
        self.also_on: Callable[[], list[str]] | None = None   # other platforms an approved dump also goes to
        self.extra_channels: list[str] = []          # e.g. ["linkedin"] once that pipeline is live
        self.lane = None                             # ClaudeLane: when set, Claude writes the posts
        self.context_extra: Callable[[], str] | None = None
        self.waiting: dict[str, dict] = {}           # subject -> {"job", "since"} caption jobs in the lane
        self.make_cover: Callable | None = None      # (subject, photo asset, title) -> cover asset | None
        self.hindi = False                           # bilingual Instagram captions (SOCIAL_HINDI=1)
        # The founder's preferences and learned rules (ADR-0030), in every prompt: Claude's and the free models'.
        self.guidance: Callable[[], str] | None = None

    # Event handler: "activity.confirmed"
    def on_activity_confirmed(self, e: Event) -> None:
        for subject in e.subjects:
            if self.lane is not None:
                self.request_caption(subject)
            else:
                self.propose(subject)

    # -- Claude-written posts (founder's rule: Claude writes the posts) --------------------------
    def request_caption(self, subject: str) -> None:
        from datetime import datetime, timezone

        from app.core.facts import Sensitivity as S
        channels = [self.channel] + self.extra_channels
        facts = self.verified(subject)
        lines = "\n".join(f"- {f.kind.replace('_', ' ')}: {f.value}" for f in facts
                          if f.kind not in ("founder_note", "media_hashes", "consent"))
        note = self.facts.current(subject, "founder_note")
        context = (f"SUBJECT: {subject}\nVerified facts:\n{lines or '- (none)'}\n"
                   f"Founder's note (context only; numbers only if listed above): "
                   f"{str(note.value)[:600] if note else ''}")
        if self.context_extra is not None:
            context += "\n\n" + self.context_extra()
        instructions = CLAUDE_CAPTION.format(
            org=self.org, sections="\n".join(f"{c.upper()}:\n<post>" for c in channels)
            + "\nCOVER:\n<a cover title for the first photo, at most 6 words>",
            rules="\n\n".join(f"{c.upper()}: " + self.prompt_for(c) for c in channels))
        job = self.lane.submit("social.caption", instructions, context, S.INTERNAL)
        self.waiting[subject] = {"job": job.id, "since": datetime.now(timezone.utc).isoformat()}

    def on_caption(self, job) -> None:
        m = re.search(r"^SUBJECT: (\S+)", job.context, re.M)
        subject = m.group(1) if m else None
        if subject is None or self.waiting.pop(subject, None) is None:
            return
        parts = parse_sections(job.result or "")
        claims, allowed = self._claims(subject)
        drafts: dict[str, Draft] = {}
        for c in [self.channel] + self.extra_channels:
            text = parts.get(c, "")
            if text and grounded(text, allowed) and len(text) <= LIMITS.get(c, 3000):
                drafts[c] = Draft(text, claims, "claude" if not getattr(job, "done_by", "").startswith("free:")
                                  else job.done_by.split(" ")[0].replace("free:", "model:"))
            elif text:
                self.log.append({"subject": subject, "channel": c, "rejected": "claude",
                                 "reason": "ungrounded number" if not grounded(text, allowed) else "too long"})
        cover = parts.get("cover", "").strip().strip('"')
        if cover and grounded(cover, allowed) and len(cover) <= 60 and self.channel in drafts:
            drafts[self.channel].cover_title = cover
        self.propose(subject, drafts)

    def expire_waiting(self, now, hours: float = 18) -> int:
        """The lane didn't run in time (PC off): a free model drafts instead, so the day's post isn't lost."""
        from datetime import datetime, timedelta
        n = 0
        for subject, w in list(self.waiting.items()):
            if now - datetime.fromisoformat(w["since"]) > timedelta(hours=hours):
                job = self.lane.jobs.get(w["job"]) if self.lane is not None else None
                if job is not None and job.status.value != "done":
                    from app.workflows.lane import JobStatus
                    job.status, job.result = JobStatus.DONE, "(timed out: drafted by a free model instead)"
                self.waiting.pop(subject)
                self.propose(subject)
                n += 1
        return n

    def prompt_for(self, channel: str) -> str:
        prompt = PROMPTS.get(channel, SYSTEM_PROMPT).format(org=self.org, about=self.brand.about)
        if self.hindi and channel == "instagram":
            prompt += ("\nAfter the English caption, add the same message in short, natural Hindi (Devanagari), "
                       "then the hashtags. Same facts, same numbers.")
        if self.guidance is not None:
            prompt += self.guidance()
        return prompt

    def cover_title(self, subject: str) -> str:
        count = next((f for f in self.verified(subject) if f.kind == "participant_count"), None)
        return f"{count.value} young engineers at work" if count is not None else "Session highlights"

    def _claims(self, subject: str) -> tuple[dict[str, ClaimLevel], set[int]]:
        count = next((f for f in self.verified(subject) if f.kind == "participant_count"), None)
        return ({count.id: ClaimLevel.E1} if count else {}), ({int(count.value)} if count else set())

    def verified(self, subject: str) -> list[Fact]:
        return [f for f in self.facts.history(subject)
                if self.facts.is_current(f.id) and f.status is Status.VERIFIED
                and f.sensitivity is not Sensitivity.PARTICIPANT]

    def draft(self, subject: str, channel: str | None = None) -> Draft:
        channel = channel or self.channel
        facts = self.verified(subject)
        count = next((f for f in facts if f.kind == "participant_count"), None)
        note_fact = self.facts.current(subject, "founder_note")
        note = str(note_fact.value) if note_fact is not None else ""
        claims = {count.id: ClaimLevel.E1} if count is not None else {}
        allowed = {int(count.value)} if count is not None else set()

        if self.router is not None:
            fact_lines = "\n".join(f"- {f.kind.replace('_', ' ')}: {f.value}" for f in facts
                                   if f.kind not in ("founder_note", "media_hashes"))
            user = (f"Verified facts:\n{fact_lines or '- (none)'}\n\n"
                    f"Founder's note (context only; do not copy numbers from it unless listed above):\n{note[:600]}")
            res = self.router.call("draft", Sensitivity.INTERNAL,
                                   {"messages": [{"role": "system",
                                                  "content": self.prompt_for(channel)},
                                                 {"role": "user", "content": user}], "max_tokens": 500},
                                   priority=Priority.BATCH)
            if isinstance(res, CallResult) and isinstance(res.output, str) and res.output.strip():
                text = res.output.strip()
                if grounded(text, allowed) and len(text) <= LIMITS.get(channel, 3000):
                    return Draft(text, claims, f"model:{res.route}")
                self.log.append({"subject": subject, "rejected": res.route, "reason": "ungrounded number"
                                 if not grounded(text, allowed) else "too long"})
        return Draft(self.template(count, channel, note, subject), claims, "template")

    def template(self, count: Fact | None, channel: str = "instagram", note: str = "", subject: str = "") -> str:
        """A post written by rules (app/plain/posts.py): about this session, in words the last posts didn't use."""
        return posts.session_post(self.org, self.brand.about, self.brand.hashtags, channel,
                                  count=int(count.value) if count is not None else None, note=note,
                                  recent=self.recent_posts(), seed=subject)

    def topic_template(self, topic: str, channel: str, recent: tuple[str, ...] = ()) -> str:
        return posts.topic_post(self.org, self.brand.about, self.brand.hashtags, channel, topic,
                                recent=[*recent, *self.recent_posts()], seed=topic)

    def recent_posts(self, most: int = 12) -> list[str]:
        """The latest post drafts, newest first, whatever became of them."""
        got = sorted((r for r in list(self.desk.requests.values()) if r.action.kind == "post"),
                     key=lambda r: r.created_at, reverse=True)
        return [r.draft for r in got[:most]]

    def propose(self, subject: str, drafts: dict[str, Draft] | None = None) -> SubmitOutcome:
        drafts = drafts or {}
        d = drafts.get(self.channel) or self.draft(subject)
        photos = self.media_for(subject) if self.media_for else []
        originals = list(photos)                       # reels and other platforms use the real photos
        if photos and self.make_cover is not None:
            title = d.cover_title or self.cover_title(subject)
            cover = self.make_cover(subject, photos[0], title)
            if cover is not None:
                photos = [cover] + photos[:9]
        shown = [p for p in photos if getattr(p, "shows_faces", False)]
        people = [f"class:{subject.split(':', 1)[1]}"] if shown else []      # the gate checks this consent
        action = OutboundAction("post", self.channel, tier=1, fact_claims=d.fact_claims, people_in_media=people)
        text = d.text
        if photos:
            blurred = sum(1 for p in photos if p.faces and p not in shown)
            text = (f"Photo dump: {len(photos)} photo{'s' if len(photos) != 1 else ''}"
                    + (f" ({blurred} with faces blurred until consent forms are in)" if blurred else "")
                    + (f" ({len(shown)} showing faces: class consent recorded)" if shown else "")
                    + (", also to " + " and ".join(also) if (also := self.also_on() if self.also_on else []) else "")
                    + "\n\n" + d.text)
        outcome = self.desk.submit(action, text, f"ai:social ({d.source})", media=[p.id for p in photos])
        if photos and self.after_dump is not None and outcome.request is not None:
            self.after_dump(subject, originals, d)
        if outcome.request is not None and outcome.notify:
            self.notify(outcome.request, outcome.notify)
        self.log.append({"subject": subject, "source": d.source, "result": outcome.decision.result.value})
        for extra in self.extra_channels:
            self.propose_on(subject, extra, originals[:4], drafts.get(extra))
        return outcome

    def propose_on(self, subject: str, channel: str, photos: list, draft: Draft | None = None) -> SubmitOutcome:
        """A version written for another platform (LinkedIn, X): its own style, same verified facts."""
        d = draft or self.draft(subject, channel)
        out = self.desk.submit(OutboundAction("post", channel, tier=1, fact_claims=d.fact_claims), d.text,
                               f"ai:social ({d.source})", media=[p.id for p in photos])
        if out.request is not None and out.notify:
            self.notify(out.request, out.notify)
        self.log.append({"subject": subject, "channel": channel, "source": d.source,
                         "result": out.decision.result.value})
        return out
