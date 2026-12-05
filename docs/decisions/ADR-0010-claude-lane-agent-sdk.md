# ADR-0010: The Claude lane through the Claude Agent SDK, on the founder's plan

Date: 5 Dec 2026. Status: accepted (founder asked for it in the ARTHUR project).

## Context

The Claude lane did its jobs with `claude -p` in a subprocess (app/trial.py) or with Claude Code pulling jobs
over the MCP bridge (tools/run_lane.*). Neither reported the plan's usage limit in a form the code could act on:
on 5 Dec a trial simply failed when the plan ran out. The router had a `claude-lane` route but no adapter.

## Decision

1. `app/router/claude_lane_sdk.py` calls Claude through the Claude Agent SDK (`claude-agent-sdk`), which runs the
   Claude Code binary it bundles, signed in with the founder's own `claude login`. If the SDK is not installed it
   uses the `claude` command with the same rules. No key is passed, read or stored.
2. If `ANTHROPIC_API_KEY` or `ANTHROPIC_AUTH_TOKEN` is set, every call refuses to run: it would bill the API.
3. A `Budget` caps calls per run (`CLAUDE_LANE_MAX_CALLS`, default 8; the trial uses `--lane-jobs`). When the plan
   reports `rejected`, the lane rests until the plan's reset time and raises `ProviderError(retry_after=...)`, so the
   router rests the route and the trial stops the lane and leaves the job queued. It never carries on into paid
   overage.
4. Queued lane jobs (strategy, captions, research) stay the main path: `lane_runner()`; research kinds get only
   WebSearch and WebFetch, other jobs get no tools, and the founder's own settings, hooks and plugins are not loaded.
5. The router adapter for `claude-lane` is registered only with `CLAUDE_LANE_DIRECT=1`. The route outranks the free
   models for reason/draft/judge, so switching it on by default would send bulk work to the plan.
6. `python -m app.router.check [--claude]` makes one tiny real call per route and prints a table (no key values).

## Consequences

- The SDK's MCP dependency wants a newer starlette than FastAPI 0.115 allows; it is optional
  (`requirements-claude.txt`, two-step install). Upgrading FastAPI would remove that wrinkle.
- Interactive Claude use and lane jobs share the plan's limits; the cap and the rest keep the lane polite.
