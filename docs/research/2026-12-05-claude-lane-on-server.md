# Can the Claude lane run headless on the server? (5 Dec 2026)

Short answer: yes, if it is the founder's own unmodified Claude Code, signed in with the founder's own plan, doing
the founder's own work. It shares the plan's usage limits with the founder's interactive use, so it needs a budget.

## What the official pages say

- **Signed-in `claude -p` uses the plan's limits.** "When you're signed in with your Claude plan, the Claude Agent SDK
  and `claude -p` still draw from your subscription limits." Monthly API credits apply only when an API key from a
  linked Console organisation is used. ([Use the Claude Agent SDK with your Claude plan](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan),
  dated 30 Oct 2026.) A June 2026 third-party summary claimed headless use moved to a separate credit; the official
  page above, which is newer, says it draws from subscription limits. Trust the official page.
- **Signing in to the unmodified binary with your own plan is allowed, including where it is hosted.** The
  authentication rules forbid third-party apps from offering Claude.ai login or routing requests through someone
  else's plan, but they do not "prevent an end user from signing in to the unmodified Claude Code binary with their
  own Claude subscription, including where a platform hosts Claude Code". ([Legal and compliance](https://code.claude.com/docs/en/legal-and-compliance))
- **Ordinary, individual use.** "Advertised usage limits for Pro, Max, and Ultra plans assume ordinary, individual
  usage of Claude Code and the Agent SDK." Pro, Max and Ultra fall under the Consumer Terms. (Same page.)
- **Not allowed:** extracting or storing the OAuth token for another program, calling the API with plan credentials,
  or letting anyone else's work run on the founder's plan.

## What this means for Anantam OS

1. Running `claude -p` on the Oracle server, logged in once by the founder (`claude login` on the server, through
   Anthropic's own flow), with `tools/run_lane.ps1`'s prompt and the `anantam-lane` MCP connector, fits the rules.
   Nothing else on the server may read Claude's credential files (CLAUDE.md already forbids it).
2. Only Anantam's own queued jobs run on the founder's plan. Team members and outside people never get a
   route to it.
3. **Limits are shared.** On 5 Dec 2026 a trial run with lane jobs stopped on the plan's usage limit while the
   founder was also using Claude Code. The lane needs a per-run job cap and should run at night (the existing
   07:40 and 21:50 schedule plus a cap), and the free-model fallback after 18 hours stays as it is.
4. Never set `ANTHROPIC_API_KEY` on the server: with it, `claude -p` would bill the API instead of the plan.

## Not yet checked

- Whether the Consumer Terms' "individual use" wording is a concern for a nonprofit's routine work done by its
  founder. Ask Anthropic support if volume grows beyond a few dozen jobs a day.
