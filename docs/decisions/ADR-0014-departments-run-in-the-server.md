# ADR-0014: Departments do their Claude work inside the server

Date: 5 Dec 2026. Status: accepted (built on branch claude/project-thread-u8hnso).

## Context

Every department that carries the brand (strategist, critic, content planner, trends, social captions, outreach
campaigns, lead research, opportunity packs) hands its work to the Claude lane. Until now a lane job only ran when
the founder's Claude Code pulled it through the MCP bridge, or inside `python -m app.trial`. On a plain
`python -m app.run` those departments queued work and never produced anything, which would make the local test
look broken. The spec allows "when the lane is off, they wait for it or go to the best free model, and the reply
says which" (docs/spec/agents-and-models.md).

The vision also lists PR and publicity (blogs, media) and opportunity discovery, which only existed as an email
mandate and as a reader of configured listing pages.

## Decision

1. `app/workflows/lane_worker.py` runs lane jobs in the server, on its own async loop. The job is claimed and
   finished on the organisation's worker thread; the slow AI call runs off it. `CLAUDE_LANE_WORKER` picks the
   mode: `off`, `claude`, `auto` (default for `app.run`), `free`.
2. Claude goes first, through the Agent SDK on the founder's own plan (ADR-0010), capped per day by
   `CLAUDE_LANE_MAX_CALLS`. Paid credentials in the environment switch Claude off; nothing falls back to paid.
3. A free model, through the router like every AI call, does a job only when Claude is missing, failing or at its
   limit, and only for jobs that need no web research. Lead research, trending sounds and opportunity research
   always wait for Claude, because a model that can't browse would invent emails, sounds and deadlines. Outreach
   pitches (campaign emails to real people) also wait for Claude.
4. Whoever did the job is recorded (`LaneJob.done_by`), shows in `drafted_by`, and the founder's message says
   when a free model wrote it.
5. `developer.build` never runs in the server: building code is for a development session.
6. PR and publicity (`app/departments/pr.py`): one blog story and press note at most every 4 days, from verified
   facts, approved like an important post, then a publish-by-hand job. No blog or press account is used.
7. Opportunities: a weekly Claude web search (`opportunity.research`) besides the listing pages.
8. The trial report has a Departments table (WORKS, WAITING, BLOCKED, UNUSABLE ANSWER, NOTHING) built from
   what the organisation holds, so a department that only queued work can't pass for one that did it.

## Consequences

- Locally, with the free keys in `.env` and Claude Code signed in, every department produces real output during
  the day without anyone running the MCP bridge. Without Claude, strategy, critique, plans, captions, campaigns
  and stories still happen on free models (labelled); research waits.
- The lane uses up to `CLAUDE_LANE_MAX_CALLS` of the founder's plan per day. Raise it deliberately.
- Free-model strategy and critique have no web research; the message says so.
