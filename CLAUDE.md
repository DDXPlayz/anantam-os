# Anantam OS: rules for Claude Code

- Read `docs/spec/` before changing architecture; record decisions as ADRs in `docs/decisions/`.
- Read `docs/spec/vision.md` first. The founder designs and runs programmes. The AOS may suggest ideas and give feedback
  for discussion, but never plans, schedules or assigns the founder's sessions.
- Free models for bulk work; Claude (the Claude lane) for posts, strategy, pitches and critiques. No low-quality cold mail.
- Small, reversible slices. Tests first. Never claim done without running `python -m unittest discover -s tests -v`.
- Never push, deploy, or touch production. Humans merge and deploy.
- Synthetic data only. Never read or copy Claude credentials. Never set `ANTHROPIC_API_KEY`.
- No paid API routes. No fallback from free to paid. Participant (children's) data never leaves the server.
- Every outbound action goes through `gate.check`; every AI call goes through `router`.
- Check `docs/research/` before researching; save new findings there with a date.
- Brand values (domain, handles, names) live only in `app/config.py` settings: they are not final yet.

## Usage habits (keep Claude limits for what matters)

- One task per session. Start a new session for unrelated work instead of growing one long thread.
- Sonnet for routine coding, tests and small fixes; Opus for architecture, strategy and important writing.
- Read only the lines you need (`sed -n`, `grep`), not whole files; never re-read a file you just wrote.
- Run the one test file you touched while iterating; the full suite once before reporting.
- No subagents unless the task truly needs parallel research.
- Check usage with `ccusage daily` (dollar figures are API-equivalent estimates, not charges).
