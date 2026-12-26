# ADR-0028: The Claude lane's pace: one daily cap, urgent work first, two at a time

Date: 2026-12-26. Status: proposed (built; the founder reviews in the pull request). Changes point 3 of ADR-0010 and
the cap in ADR-0016.

## Context

Lane jobs ran one at a time, oldest first, under a cap of 8 Claude calls (ADR-0010). The worker reset its own
counter each day, but the direct Claude route (`CLAUDE_LANE_DIRECT=1`) had a separate counter that never reset, so
after 8 calls it stayed off until a restart. Background research could hold up a post the founder had just asked
for. Every save re-serialised every lane job ever made. Jobs that only Claude can do could wait for days with nobody
told why.

## Decision

1. **One daily cap for the whole server**, India time: `CLAUDE_LANE_MAX_CALLS`, default 20, 0 switches Claude calls
   off. Queued lane jobs and direct Claude calls draw from the same `Budget` (`shared_budget`), which starts again at
   midnight IST by itself. The plan's own limit still applies: when the plan reports it is full, the lane rests until
   the reset time it gives. No paid route, no API key, as before.
2. **Urgent work first** (`KIND_PRIORITY` in `app/workflows/lane.py`): what a person asked for and is waiting on
   (posts asked for in chat, "Change" rewrites, studio drafts, letters, application packs), then approved campaigns
   and goals (and a session someone just reported), then routine scheduled work, then background research (trends,
   opportunity searches, lead scouting). A job can carry its own priority; a goal's lead search is level 1. Oldest
   first within a level. The MCP bridge uses the same order.
3. **A few at once**: `CLAUDE_LANE_CONCURRENCY` (default 2, at most 4) worker loops, never two jobs of the same kind
   together, so jobs whose order matters keep it. Claude calls themselves still start one at a time, because the
   environment guard that keeps them on the founder's plan is process-wide; free-model jobs and Claude jobs overlap.
4. **Finished jobs are dropped after `CLAUDE_LANE_KEEP_DAYS` days** (default 30), at start-up and nightly, unless an
   open work item still follows them. A finished job is written once and not re-serialised on every save.
5. **The founder is told** (daily ops note) when jobs only Claude may do have waited more than 24 hours, with the
   reason: worker off, free-only mode, Claude not signed in, today's cap used, the plan's limit, or Claude failing.

## Consequences

- More of the founder's plan can be used per day by default (20 instead of 8). The owner should set
  `CLAUDE_LANE_MAX_CALLS` to what their plan can spare alongside their own Claude Code use.
- `.env.example` documents the three settings.
