"""Growth strategist: weekly campaign proposals for one-tap approval (Final Architecture, section 9.4).

Campaigns are about communication, partnerships, outreach and fundraising. The strategist never
plans, schedules or changes the founder's programmes. Proposals are founder-only (Tier 3).
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from app.config import settings
from app.core.events import Event
from app.core.facts import Fact, FactStore, Sensitivity, Status
from app.gate.outbound import OutboundAction
from app.workflows.approvals import ApprovalDesk, ApprovalRequest
from app.workflows.lane import ClaudeLane, LaneJob, credit, lane_author

INSTRUCTIONS = """You are the growth strategist for {org}, {about}. Propose at most 3
campaigns for the next two weeks that grow reach, partnerships or funding, based only on the context below.
Rules:
- Do NOT plan, schedule or change programmes or sessions. Those belong to the founder.
- Use only facts in the context; never invent numbers or results.
- Each campaign must be doable with free tools and a small student team.
Format each campaign exactly like this, separated by a line with three dashes:
CAMPAIGN: <short title>
GOAL: <one measurable goal>
CHANNELS: <e.g. Instagram, LinkedIn, email to CSR heads>
WHY NOW: <one sentence grounded in the context>
FIRST STEP: <what the AOS would draft first for approval>
TYPE: <campaign, or pipeline if it needs a channel or capability Anantam doesn't have yet, e.g. a LinkedIn page>"""

ACTIVITY_DAYS = 21          # sessions and decisions: what is happening now
RESULTS_DAYS = 90           # outcomes and results: long enough to see what worked
RESULT_KINDS = ("outcome",)            # partnerships reach it through the shared context

FIELD = re.compile(r"^(CAMPAIGN|GOAL|CHANNELS|WHY NOW|FIRST STEP|TYPE):\s*(.+)$", re.M)
PROGRAMME_WORDS = re.compile(r"\b(schedule (a|the|more) (session|workshop)s?|run (a|more) (session|workshop)s?|"
                             r"curriculum|lesson plan)\b", re.I)


@dataclass
class Proposal:
    title: str
    goal: str
    channels: str
    why_now: str
    first_step: str
    kind: str = "campaign"            # or "pipeline": needs a channel or capability we don't have yet

    def card(self) -> str:
        return (f"Campaign: {self.title}\nGoal: {self.goal}\nChannels: {self.channels}\n"
                f"Why now: {self.why_now}\nFirst step: {self.first_step}")


def parse_proposals(text: str) -> list[Proposal]:
    out = []
    for block in re.split(r"^\s*---\s*$", text, flags=re.M):
        f = {k: v.strip() for k, v in FIELD.findall(block)}
        if f.get("CAMPAIGN") and f.get("GOAL"):
            p = Proposal(f["CAMPAIGN"], f["GOAL"], f.get("CHANNELS", ""), f.get("WHY NOW", ""),
                         f.get("FIRST STEP", ""),
                         "pipeline" if f.get("TYPE", "").strip().lower().startswith("pipeline") else "campaign")
            if not PROGRAMME_WORDS.search(p.card()):          # boundary: drop programme planning
                out.append(p)
    return out[:3]


class Strategist:
    def __init__(self, facts: FactStore, lane: ClaudeLane, desk: ApprovalDesk,
                 notify: Callable[[ApprovalRequest, list[str]], None], *, org: str = "Anantam",
                 about: str = settings.about) -> None:
        self.facts, self.lane, self.desk, self.notify, self.org = facts, lane, desk, notify, org
        self.about = about
        self.proposals: dict[str, Proposal] = {}          # approval request id -> proposal
        self.context_extra: Callable[[], str] | None = None      # shared organisation context
        self.on_considered: Callable[[LaneJob], None] | None = None    # the items it read can come off the list
        self.backlog: Callable[[], list[str]] | None = None       # open items from meetings
        self.on_pipeline: Callable[[Proposal], None] | None = None  # new channel/capability proposals
        self.results: Callable[[datetime], str] | None = None     # results as numbers over RESULTS_DAYS (ADR-0030)
        lane.on_result("strategy.weekly", self.on_result)

    def context(self, now: datetime) -> str:
        since, results_since = now - timedelta(days=ACTIVITY_DAYS), now - timedelta(days=RESULTS_DAYS)
        rows: list[Fact] = [f for f in self.facts.all()
                            if self.facts.is_current(f.id) and f.status is Status.VERIFIED
                            and f.recorded_at >= (results_since if f.kind in RESULT_KINDS else since)
                            and f.sensitivity in (Sensitivity.PUBLIC, Sensitivity.INTERNAL)
                            and f.kind in ("participant_count", "decision", *RESULT_KINDS)]
        lines = [f"- {f.recorded_at:%d %b}: {f.kind.replace('_', ' ')} = {f.value}" for f in rows]
        approved = [r for r in self.desk.requests.values() if r.status.value == "approved"]
        lines += [f"- approved {r.action.kind} on {r.action.channel}: {r.draft[:100]}" for r in approved[-5:]]
        out = "Recent verified activity and approved posts:\n" + ("\n".join(lines) or "- (nothing yet)")
        if self.results is not None and (numbers := self.results(now)):
            out += "\n" + numbers
        if self.context_extra is not None:
            out = self.context_extra() + "\n\n" + out
        if self.backlog is not None and (items := self.backlog()):
            out += "\n\nIdeas from team meetings:\n" + "\n".join(f"- {i}" for i in items[:10])
        return out

    def open_proposals(self) -> dict[str, dict]:
        """Proposals still waiting for a yes, to be saved: approving one after a restart must still count."""
        return {rid: asdict(p) for rid, p in self.proposals.items()
                if (r := self.desk.requests.get(rid)) is not None and r.status.value == "pending"}

    def weekly(self, now: datetime) -> LaneJob:
        return self.lane.submit("strategy.weekly", INSTRUCTIONS.format(org=self.org, about=self.about),
                                self.context(now), Sensitivity.INTERNAL)

    def on_result(self, job: LaneJob) -> None:
        if self.on_considered is not None:
            self.on_considered(job)
        for p in parse_proposals(job.result or ""):
            if p.kind == "pipeline" and self.on_pipeline is not None:
                self.on_pipeline(p)               # becomes a new-pipeline proposal for the founder
                continue
            note = credit(job)
            outcome = self.desk.submit(OutboundAction("campaign", "strategy", tier=3),
                                       p.card() + (f"\n\n{note}" if note else ""),
                                       f"ai:strategist ({lane_author(job)})")
            if outcome.request is not None:
                self.proposals[outcome.request.id] = p
                self.notify(outcome.request, outcome.notify)

    def on_approved(self, e: Event) -> None:
        rid = e.payload.get("request")
        p = self.proposals.get(rid)
        if p is None:
            return
        by = e.payload.get("by") or "founder"
        f = self.facts.add(Fact(subject=f"campaign:{rid}", kind="strategy", value=p.card(),
                                source=f"approval:{rid}", writer="ai:strategist",
                                sensitivity=Sensitivity.INTERNAL))
        self.facts.verify(f.id, by=by, human=True)
