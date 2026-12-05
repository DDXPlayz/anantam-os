# Handoff: the v1 prototype (written 5 Dec 2026)

Read this first, then `CLAUDE.md`, `docs/spec/vision.md`, `docs/runbook.md` and ADRs 0008 to 0013.
The v1 plan is the Claude Doc "Anantam OS: plan to v1 prototype"; this note says where each stage stands.

## Pull requests (the founder merges, in this order)

| PR | Branch | What |
|----|--------|------|
| 2 | `claude/project-thread-j2l0y8` → main | `app/media` fix and GitHub Actions; `python -m app.trial`; task D (reply sorting, funnel); task E (calls from "I'm free Thursday after 5"); "make a post about X"; brief with lead work; `tools/channel_setup.py`; morning script test; `infra/deploy.sh` |
| 3 | `claude/project-thread-04atkq` | Task F: away mode, urgent-only escalation, daily digest, acting founder (ADR-0008) |
| 4 | `claude/project-thread-iidcq9` | Command center: the redesign kit at `/api/v1/ui` on live data, wake word, barge-in, local voices (ADR-0009) |
| 5 | `claude/project-thread-x0pfez` | Claude lane through the Agent SDK on the founder's plan; `python -m app.router.check` (ADR-0010) |
| 7 | `claude/project-thread-1yz47s` | Accounts and sign-in: sessions, passkeys, opt-in face sign-in, invites, audit (ADR-0012) |
| 6 | `claude/project-thread-66kw7f` | A.R.T.H.U.R. Mobile, installable at `/api/v1/mobile/` (ADR-0011) |
| 1 | `claude/project-thread-lgimzi` → main | Graphify and dev plugins (ADR-0013) |

`claude/integration-v1` is a throwaway branch with all of them merged (one `.gitignore` conflict, both sides
kept) plus `tools/local_check.py`. All tests pass there. Build new work on it until the PRs land.

## v1 plan stages

- Stage 0 (GitHub copy works, CI): done in PR 2.
- Stage 1 (D, E, F, lane research): done (PRs 2 and 3, `docs/research/2026-12-05-claude-lane-on-server.md`).
  The real-microphone check still needs the founder in Chrome or Edge.
- Stage 2 (morning script test): `tests/test_morning_script.py`, all five steps pass on the merged branch.
- Stage 3 (real run on the PC, server rehearsal): the trial runs on the PC through Remote Control with the
  real free AI keys; the server setup and `infra/deploy.sh` were rehearsed in an Ubuntu 24.04 container
  (no systemd, Caddy or ARM yet).
- Stage 4 (dashboard redesign plugged in): PR 4, plus mobile (PR 6) and sign-in (PR 7).

## Checking a local run

- `python -m tools.local_check [--full] [--ai]`: set-up, the running server, and the founder's script on a
  private copy with every outgoing account removed.
- `python -m app.trial [--no-claude] [--lane-jobs N]`: a full synthetic day with real AI, report in
  `data/trial/<time>/report.md`.
- `python -m tools.channel_setup check | telegram`: channel readiness; links the founder's Telegram.

## What only the founder can do

Merge the PRs; a Telegram bot token; the Oracle server; the outreach domain and mailboxes; social accounts
after the branding talk; the FreeLLMAPI pool; the real-microphone check; `claude login` on the server if the
lane should run there.

## Gotchas

- Real AI keys exist only in the PC's `.env`; cloud sessions cannot reach the providers.
- The Claude lane shares the founder's plan limits: cap jobs per run.
- Local ruff may be newer than the pinned one: use `python -m ruff` (0.14.5).
- `claude-agent-sdk` wants a newer starlette than FastAPI 0.115 allows: install `requirements-claude.txt`, then
  `requirements.txt` again.

## Departments in the server (ADR-0014, branch claude/project-thread-u8hnso)

- `python -m app.run` now does Claude lane jobs itself (`CLAUDE_LANE_WORKER=auto`): your Claude first, a labelled
  free model for jobs without web research. Say "lane status" to Arthur to see what is waiting.
- New: PR stories (blog + press note, "blog" in chat), weekly Claude opportunity research, lead research starting
  when a mandate is approved.
- `python -m app.trial` ends with a Departments table: each department's real output, or why there is none.
