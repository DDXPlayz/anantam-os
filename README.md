# Anantam OS

The AI-first operating system for Anantam: a Telegram/WhatsApp PA, AI departments, a dashboard, and a
safe foundation (fact ledger, permissions, outbound gate, model router). No paid AI is ever called.

- Plan (approved 1 Dec 2026): https://claude.ai/artifact/C5gUmewUo2vy7g8b7SnHMd
- What the founder needs to do: https://claude.ai/artifact/G3ouMST2K6vcqFZWgd7twS
- Which model runs what: `docs/spec/agents-and-models.md`
- **New to the code? Read `docs/ARCHITECTURE.md`, then `CONTRIBUTING.md`.**

## Try it now, no accounts needed

`.venv\Scripts\python -m app.demo`, then open http://127.0.0.1:8000/demo. You chat as the founder in the
browser (a stand-in for Telegram), with sample data in the dashboard. Nothing is sent anywhere.

## Start it on your PC (needs only a Telegram bot token)

1. Copy `.env.example` to `.env` and put the bot token in `TELEGRAM_BOT_TOKEN`.
2. Start: `.venv\Scripts\python -m app.run`
3. Message the bot. It replies with your id. Put it in `TEAM_IDS` and `TEAM_ROLES` as it says, then restart.

Data is kept in `data\aos.db` (ignored by git). Add AI keys to `.env` whenever they exist.

## What works

| Part | What it does |
| --- | --- |
| PA (`app/pa/dispatcher.py`) | Team allow-list; reads back decisions; logs reports and asks you to confirm numbers; notes upcoming sessions you mention; handles "cancelled / postponed"; refuses to plan programmes |
| Social / PR (`app/departments/social.py`) | Drafts a post when you confirm a report; every number must match a confirmed fact, otherwise a safe template is used |
| Approvals (`app/workflows/approvals.py`) | Approve / Change / Reject buttons; gate checked before asking and again on approval |
| Hand-offs (`app/workflows/handoffs.py`) | Jobs a person must finish (final replies, sign-ups, new accounts): steps, copy-ready text, link, deadline; Done / I'll do it / Can't; nudges at most twice |
| Outreach (`app/departments/outreach.py`) | Leads (from chat or the lead scout), Claude-written campaigns approved once, sending within caps, max 2 follow-ups, inbox reading, "no thanks" is final, warm replies handed to a person with a draft |
| Partnerships (`app/departments/partnerships.py`) | Its own pitch, a brief before you talk to a possible partner, a register of partners, and a reminder to check in after a quiet month (ADR-0017) |
| Track record (`app/departments/track_record.py`) | Past work from a private file, used in pitches, applications and look-back stories only after you confirm the list (ADR-0017) |
| Opportunities (`app/departments/opportunities.py`) | Finds grants, awards, competitions and events; suggests them; Claude prepares the answers; a person submits from a guided card |
| Media (`app/media/`) | Photos the team sends are downloaded and kept on our own disk; faces found and blurred locally; the sharpest go into a photo dump shown as an album with the approval card |
| Publisher (`app/departments/publisher.py`) | Approved posts go out through the Instagram API (signed, short-lived image links); without keys or on failure they become a guided job for the social lead |
| PA brain (`app/pa/brain.py`) | Answers from real status (never guesses), labelled research, files instructions and ideas, `help` |
| Voice notes | Transcribed by local Whisper when it runs, otherwise Groq Whisper (`VOICE_NOTES_LOCAL=1`: local only), then handled like typed text; the PA says what it heard |
| Notes and context (`app/departments/notes.py`) | `programme:` shared with every department; `notes:` become decisions to confirm and department lists |
| Consent (`app/wiring_consent.py`) | Class consent after an explicit read-back; faces shown only on covered platforms; withdrawable; gate-checked |
| Reels (`app/media/reel.py`) | 9:16 H.264 reel drafts from face-safe photos; a person adds a trending sound when posting |
| Analyst (`app/departments/analyst.py`) | Instagram stats by arithmetic, weekly report, grid cohesion, cover photo chosen to fit the grid |
| LinkedIn and X (`app/departments/buffer.py`) | Platform-specific drafts; Buffer publishing when connected, guided job otherwise |
| Developer and critic (`app/departments/developer.py`, `critic.py`) | New pipelines proposed, approved, built by your Claude Code on a branch; monthly candid feedback |
| Team and safety (`app/wiring_team.py`) | Add or remove people with role templates from chat, acting founder for a period, pause and resume |
| Privacy | Originals with faces deleted after 90 days unless consented; `delete photos:` removes a session and creates a takedown job |
| Planner (`app/departments/planner.py`) | Weekly content plan for empty days (Claude), archive photos, published at the planned time |
| Brand covers (`app/media/cover.py`) | First slide of each photo dump in brand colours; settings until the branding is final |
| Meeting transcripts (`app/media/transcripts.py`) | Send a Google Meet or Tactiq transcript file: it becomes meeting notes |
| Growth engine (`app/departments/growth.py`, `app/wiring_engine.py`) | Proposes standing approvals (mandates) and runs them end to end: leads at volume via Claude's web research, mission-only pitches until the programme is final, warm-up and mailbox rotation, funnel numbers, weekly growth review, bulk opportunity approvals |
| Personal reminders (`app/wiring_personal.py`) | "remind me to ... tomorrow at 5pm" with snooze and done; friendly small talk |
| Change requests (`app/wiring_revise.py`) | "Change" + a note gives a new draft (Claude or free model), still fact-checked |
| Wins (`app/wiring_wins.py`) | Follows up on submitted applications; records results; celebration posts for awards and partnerships |
| Local AI (`app/router/adapters.py`) | Ollama on the server or your PC over Tailscale: the only routes allowed children's data; private addresses only |
| Operations (`app/wiring_ops.py`) | Failed jobs, stuck deliveries, AI outages: one plain note a day per problem |
| Reports (`app/departments/reports.py`) | Weekly founder report by email and chat, counted from records |
| Growth strategist (`app/departments/strategist.py`) | Weekly campaign proposals via the Claude lane, founder-only approval; programme planning filtered out |
| Claude lane (`app/workflows/lane.py`, `lane_worker.py`) | Jobs for your own signed-in Claude, done inside the running server with a daily cap (ADR-0016) or through `tools/claude_lane_mcp.py`; public and internal data only |
| Scheduler (`app/workflows/scheduler.py`) | Morning brief 08:17 IST, reminders 18:43 IST, strategy Sundays 19:07 IST; never repeats after a restart |
| Router (`app/router/`) | Groq, Gemini, Cloudflare, OpenRouter, Cerebras, Mistral, optional FreeLLMAPI pool; data-class rules; fallback; queue; no paid adapter |
| Storage (`app/core/journal.py`) | SQLite; facts, audit and events are append-only in the database itself; nightly backup |
| Channels (`app/channels/`) | Telegram webhook or polling, WhatsApp webhook with signature check, real senders with buttons |
| Command center (`/api/v1/ui`) | The main screen on live data: approvals, posts, leads, calls, team, autonomy, talking to Arthur (ADR-0009) |
| Phone app (`/api/v1/mobile/`) | The same, installable on a phone (ADR-0011) |
| Desktop app (`desktop/`) | Arthur always listening on a Windows PC or a Mac: wake word, notch pop-up, a hotkey to talk (ADR-0014, ADR-0030). Set up with `scripts\desktop\Install-Arthur.cmd` (Windows) or `scripts/desktop/Install-Arthur.command` (Mac) |
| The same Arthur on every device (`tools/share_home.py`, `tools/move_home.py`) | One computer holds the data; phones and other computers connect to it privately. See "Your phone, Mac and PC" in the runbook |
| Wake word (`app/voice/`) | Checks its confidence before acting: acts, asks "Did you call me?", or ignores (ADR-0013) |
| Sign-in (`app/identity/`) | Password, passkeys, opt-in face sign-in, recovery codes, invites, audit (ADR-0012) |
| Away mode (`app/pa/away.py`) | "I'm away until Sunday": only urgent things reach you, a daily digest, an acting founder (ADR-0008) |
| Calls with leads (`app/departments/scheduling.py`) | "I'm free Thursday after 5" becomes a drafted reply, then the meeting and invite |
| PR (`app/departments/pr.py`) | Blog and press-note drafts from real work; you publish them by hand |
| Classic dashboard (`/dashboard`) | The simpler page the PA's one-time links open; preview in `docs/preview/` |
| Server setup (`infra/`) | Oracle setup script, systemd service, Caddy HTTPS, nightly backups (not yet run on a real server) |

Chat commands: `track record`, `partners`, `partner: Org | kind | agreed | contact`, `partner brief: Org`,
`lead: Org | email | kind | why | name`, `campaign: name | audience | goal`,
`opportunity: https://...`, `leads`, `jobs`, `dashboard`.

Setup, stage by stage: `docs/runbook.md`. Not built yet: the website (decision D11) and live voice
calls with the PA.

## Checks

```
.venv\Scripts\python -m unittest discover -s tests
.venv\Scripts\python -m ruff check app tests tools
.venv\Scripts\python -m tools.local_check          (the running system on a private copy; add --ai for real AI)
```
