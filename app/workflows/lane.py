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

    def submit(self, kind: str, instructions: str, context: str, sensitivity: Sensitivity) -> LaneJob:
        if sensitivity not in ALLOWED:
            raise LaneError(f"{sensitivity.value} data may not enter the Claude lane")
        job = LaneJob(kind, instructions, context, sensitivity)
        self.jobs[job.id] = job
        return job

    def queued(self) -> list[LaneJob]:
        return [j for j in self.jobs.values() if j.status is JobStatus.QUEUED]

    def claim_next(self, eligible: Callable[[LaneJob], bool] | None = None) -> LaneJob | None:
        """The oldest queued job (that `eligible` accepts, if given), marked claimed."""
        if self.paused:
            return None
        now = self.clock()
        for j in self.jobs.values():           # release stale claims
            if j.status is JobStatus.CLAIMED and j.claimed_at and now - j.claimed_at > CLAIM_TIMEOUT:
                j.status, j.claimed_at = JobStatus.QUEUED, None
        nxt = min((j for j in self.queued() if eligible is None or eligible(j)),
                  key=lambda j: j.created_at, default=None)
        if nxt is not None:
            nxt.status, nxt.claimed_at = JobStatus.CLAIMED, now
        return nxt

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
        handler = self.handlers.get(job.kind)
        if handler is not None:
            handler(job)
        return job
