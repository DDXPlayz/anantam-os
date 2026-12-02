"""Self-expansion, safely: pipelines are proposed, approved by the founder, then built by the founder's own
Claude Code (the Claude lane) as a normal, tested code change that a person reviews and deploys.

The system never writes or deploys code on its own. Each pipeline has a role card: what it does, its status.
Steps only a person can do (opening an account, connecting a key) come back as a guided hand-off.
"""
from __future__ import annotations

import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.core.events import Event, EventLog
from app.core.facts import Sensitivity
from app.gate.outbound import OutboundAction
from app.workflows.approvals import ApprovalDesk, ApprovalRequest
from app.workflows.handoffs import Handoff, HandoffDesk
from app.workflows.lane import ClaudeLane, LaneJob

BUILD_INSTRUCTIONS = """You are the developer for the Anantam OS repository (Python, FastAPI; read CLAUDE.md and
docs/spec/vision.md first). The founder approved a new pipeline:
Name: {name}
Department: {department}
Goal: {goal}
Build it as a small, tested change on a new git branch named pipeline/{slug}: reuse the router, gate, approval desk
and hand-offs; free models for bulk work; anything public goes through gate.check and an approval card.
Run `.venv\\Scripts\\python -m unittest discover -s tests` and `.venv\\Scripts\\python -m ruff check .`.
Do NOT push, deploy or touch production, and never store credentials.
Reply in this exact format:
SUMMARY: <what you built, 2-4 sentences>
BRANCH: <branch name>
TESTS: <passed/failed and counts>
HANDOFF:
- <each step a person must do, e.g. create the LinkedIn page, connect Buffer, add a key to the secret file>"""


@dataclass
class PipelineCard:
    name: str
    department: str
    goal: str
    status: str = "proposed"          # proposed, approved, building, built, live, declined
    request_id: str | None = None
    branch: str = ""
    summary: str = ""
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    id: str = field(default_factory=lambda: secrets.token_hex(4))

    @property
    def slug(self) -> str:
        return re.sub(r"[^a-z0-9]+", "-", self.name.lower()).strip("-")[:40] or self.id

    def card(self) -> str:
        return (f"New pipeline: {self.name} ({self.department})\nGoal: {self.goal}\n\n"
                "Approve = your Claude Code builds it as a tested change on its own branch. Nothing goes live "
                "until you review and deploy it, and any account steps come to a person as a guided job.")


def parse_build(text: str) -> dict:
    out: dict = {"summary": "", "branch": "", "tests": "", "handoff": []}
    for key in ("SUMMARY", "BRANCH", "TESTS"):
        m = re.search(rf"^{key}:\s*(.+)$", text, re.M)
        if m:
            out[key.lower()] = m.group(1).strip()
    m = re.search(r"^HANDOFF:\s*\n(.*)", text, re.M | re.S)
    if m:
        out["handoff"] = [ln.strip(" -*\t") for ln in m.group(1).splitlines() if ln.strip(" -*\t")][:10]
    return out


class Developer:
    def __init__(self, *, desk: ApprovalDesk, lane: ClaudeLane, handoffs: HandoffDesk, events: EventLog,
                 notify_card: Callable[[ApprovalRequest, list[str]], None],
                 notify_handoff: Callable[[Handoff, list[str]], None],
                 tell_founders: Callable[[str], None]) -> None:
        self.desk, self.lane, self.handoffs, self.events = desk, lane, handoffs, events
        self.notify_card, self.notify_handoff, self.tell_founders = notify_card, notify_handoff, tell_founders
        self.cards: dict[str, PipelineCard] = {}
        lane.on_result("developer.build", self.on_built)

    def propose(self, name: str, department: str, goal: str) -> PipelineCard:
        c = PipelineCard(name.strip()[:80], department.strip().lower()[:40] or "other", goal.strip()[:400])
        self.cards[c.id] = c
        out = self.desk.submit(OutboundAction("pipeline", "system", tier=3), c.card(), "ai:developer")
        if out.request is not None:
            c.request_id = out.request.id
            self.notify_card(out.request, out.notify)
        return c

    def _by_request(self, rid) -> PipelineCard | None:
        return next((c for c in self.cards.values() if c.request_id == rid), None)

    def on_approved(self, e: Event) -> None:
        c = self._by_request(e.payload.get("request"))
        if c is None:
            return
        c.status = "building"
        self.lane.submit("developer.build",
                         BUILD_INSTRUCTIONS.format(name=c.name, department=c.department, goal=c.goal, slug=c.slug),
                         f"PIPELINE_ID: {c.id}", Sensitivity.INTERNAL)
        self.events.publish(Event(type="pipeline.building", source="developer", payload={"pipeline": c.id}))

    def on_rejected(self, e: Event) -> None:
        c = self._by_request(e.payload.get("request"))
        if c is not None:
            c.status = "declined"

    def on_built(self, job: LaneJob) -> None:
        m = re.search(r"PIPELINE_ID: (\w+)", job.context)
        c = self.cards.get(m.group(1)) if m else None
        if c is None:
            return
        r = parse_build(job.result or "")
        c.status, c.branch, c.summary = "built", r["branch"], r["summary"]
        self.tell_founders(f"Pipeline built: {c.name}\n{r['summary']}\nBranch: {r['branch'] or '?'} · "
                           f"Tests: {r['tests'] or '?'}\nReview and deploy it when you're ready; nothing is live yet.")
        if r["handoff"]:
            h = Handoff(title=f"Set up {c.name}", why="The new pipeline needs a few steps only a person can do.",
                        steps=r["handoff"] + ["Tap Done when all steps are finished."], needs="accounts.open",
                        source=f"pipeline:{c.id}")
            h, people = self.handoffs.create(h)
            self.notify_handoff(h, people)
        self.events.publish(Event(type="pipeline.built", source="developer", payload={"pipeline": c.id}))
