# ADR-0009: The live A.R.T.H.U.R. command center

Date: 5 Dec 2026. Status: proposed (built from the redesign kit the founder asked for; the founder merges).

## Context

A separate agent produced a redesign kit (`arthur-command-center-kit.zip`): one 142 KB HTML prototype, a thin
FastAPI router, voice helpers and a test. The prototype runs on made-up data and loads Tailwind, three.js, Lucide and
Google Fonts from CDNs. The router was written against names the server doesn't have (`state.executor`,
`state.approvals`, `verify_session`, `posts.approve`, ...). The classic dashboard only showed new items after a reload.

## Decision

- A new page at **`/api/v1/ui`** (`app/api/command_center.py`, `app/dashboard/command.py`,
  `app/dashboard/command_center/`). The kit's layout (left rail, core overview, orb, live feed, sections) in the
  classic dashboard's red HUD. The classic `/dashboard` stays and links to it.
- **Real data only.** `/api/v1/state` is one JSON picture per signed-in person, built on the worker thread from
  the same snapshot as the classic page plus: the funnel and promising leads (task D), calls booked, offered and
  waiting (task E), away mode (task F) and today's brief. Each part shows only to people with the permission
  (founder-only: away, brief; `people.view`: team, names and permissions only, never chat ids).
- **Actions use the existing paths**: approve/reject through `ApprovalDesk.handle_button`, jobs through the hand-off
  buttons, away mode and "free for Acme: Thursday after 5" through the dispatcher via `Talk`, so the gate, router
  and permission rules are unchanged. Every POST needs the session's CSRF token.
- **Live updates.** A pulse moves on every published event (an `EventLog` listener) and every queued message;
  `/api/v1/events` (server-sent events) says "changed" and the page fetches the picture again. The classic
  dashboard listens too and swaps its lists in place, keeping the conversation. Inputs being typed in are not
  redrawn until they lose focus.
- **Nothing from outside.** No CDN, web font or 3D library: system fonts and a CSS orb. Strict CSP:
  `script-src 'self'; style-src 'self'`, no inline script or style.
- **Voice.** Same as ADR-0007 (Record goes through the router; hands-free uses the browser's speech service and
  says so). Added: barge-in while A.R.T.H.U.R. is talking ("wait", "stop", or three words that aren't its own
  voice), "hmm"/"okay" ignored, a Stop button and Escape. `app/voice/pipeline.py` keeps the kit's pre-roll buffer
  and end-of-turn logic as tested pure code for a future server-side microphone path.

## Left out of the kit, and why

- **Face ("gaze") sign-in and passkeys**: mock-ups only, and a face template is biometric data; sign-in stays the
  one-time chat link. Needs its own decision.
- **Kokoro / Chatterbox / Piper speech engines**: they would call a local model outside the router (CLAUDE.md:
  every AI call goes through the router). Add them later as router routes on the founder's PC.
- **Wake word via openWakeWord in the browser**: needs a trained model file; not in the kit.
- **Team invites and autonomy-lane switches from the page**: the kit's endpoints only broadcast an event or granted
  roles by template without the chat's checks. Roles and autonomy stay in chat for now.
- **"Request a post" form and the made-up departments, providers and conversations**: no matching backend yet;
  ask in the talk box instead.

## Consequences

- One more long-lived connection per open page (server-sent events, ends after 30 minutes and reconnects).
- Hands-free and barge-in have not been tried with a real microphone and speakers; echo filtering is a heuristic.
