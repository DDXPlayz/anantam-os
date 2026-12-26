"""The lane worker: does Claude lane jobs inside the running server, so every department does real work
without anyone running Claude Code by hand.

Before this, lane jobs (strategy, critic, content plan, trends, captions, campaigns, lead research,
application packs) only ran when the founder's Claude Code pulled them through the MCP bridge, or in a trial.
On a plain `python -m app.run` they waited forever.

Modes (env CLAUDE_LANE_WORKER):
  off     the worker does nothing; jobs wait for the MCP bridge as before (the default outside app.run)
  claude  only the founder's Claude (Agent SDK, signed-in plan; app/router/claude_lane_sdk.py)
  auto    Claude first; when Claude isn't installed, is resting at the plan's limit or fails, a free model
          does the jobs that need no web research (app.run's default)
  free    free models only, for the jobs that need no web research

Rules that never bend:
- Free models go through the router like every other AI call, free routes only (CLAUDE.md).
- Jobs that need real web research (lead emails, trending sounds, finding opportunities) are never given to a
  free model, which can't browse and would invent them. Outreach pitches (emails to real people) are Claude's
  too (CLAUDE.md). They wait for Claude; the trial uses a marked stand-in campaign instead.
- `developer.build` writes code: that is for a development session, never the server.
- Every job done by a free model is labelled (job.done_by) and the founder is told which model wrote it.
- Claude calls are capped per day, India time (CLAUDE_LANE_MAX_CALLS, default 20, one cap for the whole server;
  see app/router/claude_lane_sdk.py): the lane shares the founder's plan.

Order and pace:
- The most urgent job goes first (app/workflows/lane.py KIND_PRIORITY): what a person asked for, then approved
  campaigns, then routine work, then background research.
- Up to CLAUDE_LANE_CONCURRENCY jobs (default 2, at most 4) run at once, never two of the same kind, so jobs that
  depend on each other's order stay in order.
- Finished jobs are dropped after CLAUDE_LANE_KEEP_DAYS days (default 30), so saving doesn't rewrite all history.
"""
from __future__ import annotations

import os
import shutil
import time
from collections.abc import Callable
from datetime import datetime, time as clock_time, timedelta, timezone

from app.config import settings
from app.workflows.lane import ClaudeLane, LaneJob
from app.workflows.scheduler import Job

MODES = ("off", "auto", "claude", "free")
NEVER_FREE = ("growth.leads", "social.trends", "opportunity.research", "outreach.campaign",
              "outreach.letter")
NEVER_HERE = ("developer.build",)
RETRY_AFTER = 30 * 60.0            # a job no route could do now is tried again after this
IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_CONCURRENCY, MAX_CONCURRENCY = 2, 4
DEFAULT_KEEP_DAYS = 30
WAITING_TOO_LONG = timedelta(hours=24)  # a job only Claude may do, waiting longer than this, is told to the founder


def _whole(text: str | None, default: int, low: int, high: int) -> int:
    try:
        return min(high, max(low, int(text))) if text else default
    except ValueError:
        return default

FREE_SYSTEM = """You are doing one job for the assistant system of {org}, a {short}.
Do exactly what the instructions say, using only the context given. You cannot browse the web: never invent
facts, numbers, names, links or email addresses. Reply with the finished result only, in exactly the format the
instructions ask for: no preamble, no notes.

INSTRUCTIONS:
{instructions}"""


class LaneWorker:
    def __init__(self, lane: ClaudeLane, router=None, runner: Callable[[LaneJob], str] | None = None, *,
                 mode: str = "auto", clock: Callable[[], float] = time.time,
                 after: Callable[[], None] | None = None, concurrency: int = DEFAULT_CONCURRENCY,
                 keep_days: int = DEFAULT_KEEP_DAYS) -> None:
        if mode not in MODES:
            raise ValueError(f"CLAUDE_LANE_WORKER must be one of {', '.join(MODES)}")
        self.lane, self.router, self.runner, self.mode, self.clock = lane, router, runner, mode, clock
        self.after = after                     # e.g. deliver messages and save, after a job finishes
        self.resting_until = 0.0               # Claude is at the plan's limit until then
        self.retry_at: dict[str, float] = {}   # job id -> not before
        self.recent: list[dict] = []           # last jobs done, for status and the trial report
        self.errors: list[str] = []
        self.idle_seconds = 30.0
        self.concurrency = max(1, min(MAX_CONCURRENCY, concurrency))
        self.keep_days = keep_days
        self.working: dict[str, str] = {}      # job id -> kind, claimed by this worker and not finished yet

    # -- what can be done now ----------------------------------------------------------------------------
    @property
    def enabled(self) -> bool:
        return self.mode != "off"

    def claude_ready(self) -> bool:
        return self.mode in ("auto", "claude") and self.runner is not None and self.clock() >= self.resting_until

    def free_allowed(self, job: LaneJob) -> bool:
        return self.mode in ("auto", "free") and self.router is not None and not job.kind.startswith(NEVER_FREE)

    def nobody(self, kind: str) -> bool:
        """True when this worker runs but has no Claude to call and no free model may do it: it would wait forever."""
        free = self.mode != "claude" and self.router is not None and not kind.startswith(NEVER_FREE)
        return self.enabled and (self.runner is None or self.mode == "free") and not free

    def eligible(self, job: LaneJob) -> bool:
        if job.kind.startswith(NEVER_HERE) or self.clock() < self.retry_at.get(job.id, 0.0):
            return False
        if job.kind in self.working.values():  # one job of a kind at a time: their order may matter
            return False
        return self.claude_ready() or self.free_allowed(job)

    # -- the three steps (claim and finish on the organisation's thread; work anywhere) ----------------------
    def claim(self) -> LaneJob | None:
        if not self.enabled or len(self.working) >= self.concurrency:
            return None
        job = self.lane.claim_next(self.eligible)
        if job is not None:
            self.working[job.id] = job.kind
        return job

    def work(self, job: LaneJob) -> tuple[str | None, str]:
        """(text, done_by), or (None, why not). Slow: Claude can take minutes. Touches no shared state but
        this worker's own rest time."""
        why = "no route"
        if self.claude_ready():
            try:
                text = (self.runner(job) or "").strip()
                if text:
                    return text, "claude"
                why = "claude returned nothing"
            except Exception as exc:  # limit, timeout, not signed in: fall back or wait
                retry = getattr(exc, "retry_after", None)
                if retry is not None:
                    self.resting_until = self.clock() + float(retry)
                why = f"claude: {type(exc).__name__}: {str(exc)[:160]}"
                self.errors.append(f"{job.kind}: {why}")
        if self.free_allowed(job):
            return self._free(job)
        return None, why

    def _free(self, job: LaneJob) -> tuple[str | None, str]:
        from app.router.policy import CallResult, Priority
        res = self.router.call("reason", job.sensitivity, {"messages": [
            {"role": "system", "content": FREE_SYSTEM.format(
                org=settings.org_name, short=settings.short, instructions=job.instructions)},
            {"role": "user", "content": "CONTEXT:\n" + (job.context or "(none)")}], "max_tokens": 2500},
            priority=Priority.BATCH, avoid_families={"claude"})
        if isinstance(res, CallResult) and isinstance(res.output, str) and res.output.strip():
            by = "claude" if res.route.startswith("claude") else f"free:{res.route} ({res.model})"
            return res.output.strip(), by
        return None, f"free models: {getattr(res, 'reason', 'no answer')}"

    def finish(self, job: LaneJob, text: str | None, by: str, seconds: float = 0.0) -> bool:
        self.working.pop(job.id, None)
        if text is None:
            self.lane.release(job.id)
            self.retry_at[job.id] = self.clock() + RETRY_AFTER
            self.recent.append({"kind": job.kind, "by": None, "why": by, "seconds": round(seconds)})
        else:
            job.done_by = by
            try:
                self.lane.complete(job.id, text, written_by="Claude lane" if by == "claude" else by.split(" ")[0])
            except Exception as exc:  # a department's handler failed: record it, the job is done either way
                self.errors.append(f"{job.kind} handler: {type(exc).__name__}: {str(exc)[:200]}")
            self.retry_at.pop(job.id, None)
            self.recent.append({"kind": job.kind, "by": by, "seconds": round(seconds)})
        self.recent = self.recent[-50:]
        self.errors = self.errors[-50:]
        if self.after is not None:
            self.after()
        return text is not None

    def step(self) -> bool:
        """Claim, work and finish one job in this thread (tests, the trial). False when nothing was done."""
        job = self.claim()
        if job is None:
            return False
        t0 = time.monotonic()
        text, by = self.work(job)
        return self.finish(job, text, by, time.monotonic() - t0)

    def prune(self, keep: set[str] | None = None) -> list[str]:
        """Finished jobs older than keep_days go (the ids in `keep`, e.g. still followed by the work board, stay)."""
        return self.lane.prune(self.keep_days, keep)

    # -- for the founder ---------------------------------------------------------------------------------------
    def only_claude(self, job: LaneJob) -> bool:
        """Only Claude may do this job here (it needs web research, or no free model may be used)."""
        return not job.kind.startswith(NEVER_HERE) and not self.free_allowed(job)

    def why_not_claude(self) -> str:
        """Why Claude isn't doing work right now, in plain words ("" when it could)."""
        budget = getattr(self.runner, "budget", None)
        if self.mode == "off":
            return ("the lane worker is off (CLAUDE_LANE_WORKER=off) and no Claude Code has taken them through "
                    "the bridge")
        if self.mode == "free":
            return "the lane worker is set to free models only (CLAUDE_LANE_WORKER=free)"
        if self.runner is None:
            return ("Claude isn't signed in on this computer: run `claude`, then /login, with the founder's plan "
                    "(no API key)")
        if budget is not None and budget.capped:
            return (f"today's cap of {budget.max_calls} Claude calls is used (CLAUDE_LANE_MAX_CALLS); it starts "
                    "again at midnight India time")
        if self.clock() < self.resting_until or (budget is not None and budget.clock() < budget.resting_until):
            return "the Claude plan's usage limit is reached; the lane rests until it resets"
        last = next((e for e in reversed(self.errors) if "claude" in e), "")
        return f"Claude calls are failing ({last[:160]})" if last else ""

    def stuck(self, now: datetime) -> list[LaneJob]:
        """Jobs only Claude may do that have waited longer than a day."""
        return [j for j in self.lane.queued() if self.only_claude(j) and now - j.created_at > WAITING_TOO_LONG]

    def status(self) -> dict:
        waiting = self.lane.queued()
        return {"mode": self.mode, "claude": self.runner is not None,
                "claude_resting": self.clock() < self.resting_until,
                "waiting": len(waiting), "working": len(self.working), "concurrency": self.concurrency,
                "waiting_for_claude": sorted({j.kind for j in waiting
                                              if not self.claude_ready() and not self.free_allowed(j)}),
                "recent": self.recent[-10:], "errors": self.errors[-5:]}

    def summary(self) -> str:
        s = self.status()
        if not self.enabled:
            return "The lane worker is off: Claude lane jobs wait for your Claude Code (MCP bridge)."
        who = ("your Claude" + (" (resting at the plan's limit)" if s["claude_resting"] else "")
               if s["claude"] else "no Claude (not installed or switched off)")
        free = " and free models for jobs without web research" if self.mode in ("auto", "free") else ""
        lines = [f"Lane worker: {self.mode}, using {who}{free}. {s['waiting']} job(s) waiting."]
        if s["waiting_for_claude"]:
            lines.append("Waiting for Claude (need web research): " + ", ".join(s["waiting_for_claude"]) + ".")
        done = [r for r in s["recent"] if r["by"]]
        if done:
            lines.append("Recently done: " + "; ".join(f"{r['kind']} by {r['by']}" for r in done[-5:]) + ".")
        return " ".join(lines)


def claude_runner_from_env(env: dict[str, str]):
    """The founder's Claude through the Agent SDK, or None if it can't (or mustn't) run here."""
    from app.router.claude_lane_sdk import lane_runner, paid_credentials_present, shared_budget
    if paid_credentials_present(env):
        return None                                  # it would bill the API: never
    try:
        import claude_agent_sdk  # noqa: F401
    except ImportError:
        if shutil.which("claude") is None:
            return None
    return lane_runner(shared_budget(env))           # one daily cap with direct Claude calls


def build_worker(org, env: dict[str, str] | None = None) -> LaneWorker:
    env = os.environ if env is None else env
    mode = (env.get("CLAUDE_LANE_WORKER") or "off").strip().lower()
    if mode not in MODES:
        org.scheduler.errors.append(f"CLAUDE_LANE_WORKER={mode!r} is not one of {MODES}; using off")
        mode = "off"
    runner = claude_runner_from_env(env) if mode in ("auto", "claude") else None

    def after() -> None:
        org.deliver()
        org.save_state()
    worker = LaneWorker(org.lane, org.router, runner, mode=mode, after=after,
                        concurrency=_whole(env.get("CLAUDE_LANE_CONCURRENCY"), DEFAULT_CONCURRENCY, 1,
                                           MAX_CONCURRENCY),
                        keep_days=_whole(env.get("CLAUDE_LANE_KEEP_DAYS"), DEFAULT_KEEP_DAYS, 1, 3650))

    def prune(now=None) -> int:
        work = getattr(org, "work", None)
        keep = {w.refs.get("lane", "") for w in work.items.values() if w.open} if work is not None else set()
        gone = worker.prune(keep)
        if gone:
            if org.journal is not None:
                with org.journal.together():
                    for jid in gone:
                        org.journal.delete_record("lane", jid)
            org.lane_saved_done.difference_update(gone)
        return len(gone)

    worker.prune_saved = prune
    prune()                                          # at start-up, then nightly
    org.scheduler.add(Job("lane_prune", clock_time(3, 23), prune))
    return worker
