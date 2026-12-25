# Anantam OS: architecture overview (for reviewers and contributors)

Start here, then read `docs/spec/vision.md` (what the founder wants) and the decisions in `docs/decisions/`
(ADR-0001 to ADR-0016).

## The idea in one paragraph

A.R.T.H.U.R. is the founder's single point of contact, a Jarvis-style assistant on Telegram, WhatsApp and the
dashboard. Behind him, AI departments do Anantam's publicity, outreach and growth work:
- **Social:** posts, reels, the content plan, trends.
- **Growth:** leads, cold email, follow-ups.
- **Opportunities:** grants, competitions, CSR.
- **Strategy, critic, developer:** propose, review, and build new pipelines.

The system proposes and prepares. People approve, then do the human-only steps: final conversations with
leads, sign-ups, legal declarations. The founder designs and runs the programmes, and the system never plans or
schedules them.

## Layers

```
 Channels          Telegram (polling or webhook) · WhatsApp · demo chat (FastAPI)
      │            Screens: command center (/api/v1/ui), phone app (/api/v1/mobile/), classic /dashboard,
      │            Windows tray app (desktop/ + app/desktop/, wake word in app/voice/)
      │            Sign-in: app/identity/ (password, passkey, opt-in face), one session for every screen
      │
 PA                app/pa/: dispatcher (who is speaking, wake word, read-backs, the "latest question" rule),
      │            persona (voice), brain (answers grounded in status), speech acts, reminders, brief
      │
 Departments       app/departments/: social, outreach, growth (mandates), opportunities, scout, strategist,
      │            critic, developer, analyst, planner, publisher, platforms (Facebook, YouTube), mailbox, trends,
      │            pr (blog and press notes), scheduling (calls with leads), partnerships (pitch, briefs,
      │            partner register), track_record (past work, used once the founder confirms it) (ADR-0017)
      │            Asked in plain words through app/pa/intents.py; followed on the work board
      │            (app/workflows/work.py, app/wiring_work.py, ADR-0019)
      │
 Studio            app/studio/: the photo library (drop, sort, score, label), choosing photos, drafts and the bridge
      │            to the private design pipeline; wired in app/wiring_studio.py, API app/api/studio.py (ADR-0018, ADR-0020)
      │
 Workflows         app/workflows/: approvals desk, hand-offs, graduated autonomy, watchdog, Claude lane
      │            and its in-server worker (ADR-0016), scheduler
      │
 Safety core       app/core/: fact ledger + event log + audit (append-only SQLite journal)
                   app/gate/outbound.py: EVERY outbound action is checked (facts verified, consent, caps,
                   kill switches, the approval tier)
                   app/access/permissions.py: grants, roles and delegation, default deny
                   app/router/: EVERY AI call goes through it (data classes, free routes only, measured limits,
                   queueing)
```

Wiring: `app/wiring.py` builds the org, and the `app/wiring_*.py` files attach each department or feature.

## The rules that must never break

1. **Every outbound action goes through `gate.check`.** Posts, emails and applications are refused if a fact
   isn't verified, consent is missing, a cap is reached, or something is paused.
2. **Every AI call goes through `router`.** It must declare its data class: public, internal, confidential or
   participant.
3. **No paid AI routes, and no fallback from free to paid.** The bulk work uses free providers and an optional
   self-hosted pool (ADR-0006). Quality writing (posts, pitches, strategy) is done by the founder's own Claude
   through the "Claude lane" (`tools/claude_lane_mcp.py`).
4. **Children's (participant) data never leaves Anantam's own machines.** It is only allowed on local model
   routes.
5. **Faces stay blurred until a class consent is recorded.** Unblurred originals are deleted after 90 days.
6. **People approve first.**
   - Autonomy is earned: after a clean track record a standing approval can be granted, with a heads-up and a
     Stop button (ADR-0005).
   - Founder-level access is never given from chat.
7. **Secrets live only in `.env`**, which git ignores. Never in code, docs, tests or chat.

## Key flows

- **Report to post:**
  - Someone says "session done, 30 kids" and adds photos.
  - A.R.T.H.U.R. reads it back for confirmation; the number becomes a verified fact.
  - Social drafts a photo dump and a reel: faces blurred, a trending sound attached.
  - It goes to the approval card, then the publisher (Instagram, with cross-posting to Facebook and YouTube).
- **Growth:**
  - The engine proposes a mandate ("100 CSR emails a day for 30 days?") and the founder approves it once.
  - Claude researches leads and writes the pitch.
  - The founder reviews the daily email batch; follow-ups go out.
  - The inbox is triaged, and warm replies are handed to a person as a job.
  - A meeting is recorded with a calendar invite, and a weekly review follows.
- **A request in plain words:**
  - "Find grants we can apply for" is recognised by a rule and becomes a numbered item for one department.
  - Its state is read from the AI job, approval card or hand-off behind it, and shown on every screen.
  - "Increase our visibility" becomes a goal: a plan, the steps that suit it (ADR-0025) and a count at the end,
    each building on the ones before, saved across restarts.
- **Self-care:** the watchdog checks the Claude lane, delivery, jobs, posting and bounce rate. It tells the
  founder once, and pauses outreach itself if bounces get dangerous.

## Status (23 Dec 2026)

- The v1 prototype code is complete: about 870 automated tests pass.
- Free AI (Groq, Cloudflare, the local pool) has answered for real on the founder's PC. No outgoing account
  (Telegram, email, social) is connected yet; those are exercised with fakes.
- What is done and what is left: `docs/handoff/2026-12-23-full-system.md`. Setup stages: `docs/runbook.md`.
