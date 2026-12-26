"""The Claude lane: jobs for the founder's own Claude Code (Final Architecture, section 6.4).

The server never holds Claude credentials. It queues jobs; the founder's Claude Code pulls them
through the MCP bridge (tools/claude_lane_mcp.py), does the work under the founder's own
subscription, and posts the result back. Only public and internal data may enter the lane.
"""
from __future__ import annotations

import enum
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from app.core.facts import Sensitivity

ALLOWED = {Sensitivity.PUBLIC, Sensitivity.INTERNAL}
CLAIM_TIMEOUT = timedelta(hours=2)        # a claimed job comes back to the queue if no result arrives


class LaneError(Exception):
    pass


class JobStatus(str, enum.Enum):
    QUEUED = "queued"
    CLAIMED = "claimed"
    DONE = "done"


@dataclass
class LaneJob:
    kind: str                     # e.g. "strategy.weekly", "post.important"
    instructions: str             # what Claude should do, self-contained
    context: str                  # facts and material, already filtered to public/internal
    sensitivity: Sensitivity
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    status: JobStatus = JobStatus.QUEUED
    claimed_at: datetime | None = None
    result: str | None = None
    id: str = field(default_factory=lambda: secrets.token_hex(6))
    written_by: str = "Claude lane"   # who really wrote the result; anything else is shown on the draft
    done_by: str = ""             # "claude", "free:<route>" (lane worker fallback), or "" (MCP bridge / unknown)
    priority: int | None = None   # lower goes first; None: by kind (KIND_PRIORITY)
    finished_at: datetime | None = None


# Who goes first when the lane is busy (lower first; the oldest first within a level):
#   0  a person asked and is waiting (a post asked for in chat, a "Change", a studio draft, a letter, an application)
#   1  approved campaigns and goals, and a session someone just reported
#   2  routine work on a schedule (weekly strategy, content plan, critiques, reviews, briefs, stories)
#   3  background research (trends, opportunity searches, lead scouting)
KIND_PRIORITY = {
    "social.post": 0, "social.revise": 0, "social.studio": 0, "outreach.letter": 0, "opportunity.pack": 0,
    "outreach.campaign": 1, "strategy.plan": 1, "pr.angles": 1, "social.caption": 1,
    "social.trends": 3, "opportunity.research": 3, "growth.leads": 3,
}
ROUTINE = 2


def rank(job: LaneJob) -> int:
    return job.priority if job.priority is not None else KIND_PRIORITY.get(job.kind, ROUTINE)


def lane_author(job: LaneJob) -> str:
    """Who did a lane job, for drafted_by and fact writers."""
    return job.done_by.split(" ")[0] if job.done_by.startswith("free:") else job.written_by


def credit(job: LaneJob) -> str:
    """A short note for the founder when a free model, not Claude, did a lane job. Empty for Claude."""
    if job.done_by.startswith("free:"):
        return f"(Written by a free model, {job.done_by[5:]}: the Claude lane was unavailable. No web research.)"
    return ""


class ClaudeLane:
    def __init__(self, clock: Callable[[], datetime] | None = None) -> None:
        self.jobs: dict[str, LaneJob] = {}
        self.handlers: dict[str, Callable[[LaneJob], None]] = {}
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.paused = False

    def on_result(self, kind: str, handler: Callable[[LaneJob], None]) -> None:
        self.handlers[kind] = handler

    def submit(self, kind: str, instructions: str, context: str, sensitivity: Sensitivity, *,
               priority: int | None = None) -> LaneJob:
        if sensitivity not in ALLOWED:
            raise LaneError(f"{sensitivity.value} data may not enter the Claude lane")
        job = LaneJob(kind, instructions, context, sensitivity, priority=priority)
        self.jobs[job.id] = job
        return job

    def queued(self) -> list[LaneJob]:
        return [j for j in self.jobs.values() if j.status is JobStatus.QUEUED]

    def claim_next(self, eligible: Callable[[LaneJob], bool] | None = None) -> LaneJob | None:
        """The most urgent queued job, oldest first within its level (that `eligible` accepts, if given),
        marked claimed."""
        if self.paused:
            return None
        now = self.clock()
        for j in self.jobs.values():           # release stale claims
            if j.status is JobStatus.CLAIMED and j.claimed_at and now - j.claimed_at > CLAIM_TIMEOUT:
                j.status, j.claimed_at = JobStatus.QUEUED, None
        nxt = min((j for j in self.queued() if eligible is None or eligible(j)),
                  key=lambda j: (rank(j), j.created_at), default=None)
        if nxt is not None:
            nxt.status, nxt.claimed_at = JobStatus.CLAIMED, now
        return nxt

    def prune(self, keep_days: int, keep: set[str] | None = None) -> list[str]:
        """Drop finished jobs older than `keep_days` (by when they finished; by when they were made for jobs saved
        before that was recorded), except the ids in `keep`. Returns the dropped ids."""
        cut = self.clock() - timedelta(days=keep_days)
        old = [j.id for j in self.jobs.values() if j.status is JobStatus.DONE and j.id not in (keep or set())
               and (j.finished_at or j.created_at) < cut]
        for jid in old:
            del self.jobs[jid]
        return old

    def release(self, job_id: str) -> None:
        """Put a claimed job back in the queue (the worker couldn't do it now)."""
        job = self.jobs.get(job_id)
        if job is not None and job.status is JobStatus.CLAIMED:
            job.status, job.claimed_at = JobStatus.QUEUED, None

    def complete(self, job_id: str, result: str, written_by: str = "Claude lane") -> LaneJob:
        job = self.jobs.get(job_id)
        if job is None:
            raise LaneError("unknown job")
        if job.status is JobStatus.DONE:
            raise LaneError("job already completed")
        job.status, job.result, job.written_by = JobStatus.DONE, result.strip(), written_by
        job.finished_at = self.clock()
        handler = self.handlers.get(job.kind)
        if handler is not None:
            handler(job)
        return job
