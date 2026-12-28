"""The critic: honest, specific feedback on how Anantam comes across to funders, juries and partners.

Advice for discussion only. It never changes, plans or schedules programmes; the founder decides.
Its notes are saved unconfirmed. Only notes the founder acknowledges (ADR-0030) reach the departments' prompts.
"""
from __future__ import annotations

from collections.abc import Callable

from app.core.facts import Fact, FactStore, Sensitivity
from app.workflows.lane import ClaudeLane, LaneJob, credit, lane_author

INSTRUCTIONS = """You are a candid adviser to the founder of {org}. Using only the context below, give honest
feedback on how Anantam's work and positioning come across to funders, award juries, CSR teams and schools.
Be specific and kind but direct (for example: "the STEM kit reads as generic; a distinctive challenge format
would stand out"). This is for discussion: never schedule, assign or plan sessions.
Format:
VERDICT: <one sentence>
STRENGTHS:
- <up to 3>
WEAKNESSES:
- <up to 3, each with why it matters>
IDEAS TO DISCUSS:
- <up to 3 concrete ideas>"""


class Critic:
    def __init__(self, facts: FactStore, lane: ClaudeLane, context: Callable[[], str],
                 tell_founders: Callable[[str], None], org: str = "Anantam") -> None:
        self.facts, self.lane, self.context, self.tell_founders, self.org = facts, lane, context, tell_founders, org
        # (fact, message) -> show the founders the notes with an Acknowledge button; plain text when unset
        self.on_saved: Callable[[Fact, str], None] | None = None
        lane.on_result("critic.review", self.on_result)

    def request(self, about: str = "") -> LaneJob:
        focus = f"THE FOUNDER ASKS ABOUT: {about[:300]}\n\n" if about else ""
        return self.lane.submit("critic.review", INSTRUCTIONS.format(org=self.org), focus + self.context(),
                                Sensitivity.INTERNAL)

    def on_result(self, job: LaneJob) -> None:
        text = (job.result or "").strip()
        if not text:
            return
        f = self.facts.add(Fact(subject="org:anantam", kind="critique", value=text[:4000], source=f"lane:{job.id}",
                                writer=f"ai:critic ({lane_author(job)})", sensitivity=Sensitivity.INTERNAL))
        note = credit(job)
        message = ("The critic's notes, for discussion (nothing changes unless you decide):\n\n"
                   + text[:3500] + (f"\n\n{note}" if note else ""))
        if self.on_saved is not None:
            self.on_saved(f, message)
        else:
            self.tell_founders(message)
