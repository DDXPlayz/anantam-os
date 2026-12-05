# ADR-0009: The A.R.T.H.U.R. command center (the redesign kit)

Date: 5 Dec 2026. Status: proposed (the founder asked for the kit to be implemented exactly as designed; they merge).

## Context

A separate agent produced `arthur-command-center-kit.zip`: the page `arthur-command-center.html`, a router
(`app/api/command_center.py`), voice helpers (`app/voice/`) and a test. The page ran on built-in sample data and
loaded Tailwind, three.js, Lucide and Google Fonts from CDNs. The router used names the server doesn't have.

## Decision

- **The kit's page is the command center, at `/api/v1/ui`**, with its layout, look, motion, sections and copy. The
  classic `/dashboard` stays and links to it.
- **Its libraries and fonts are served from our server** (`app/dashboard/vendor/`, licences in its README), so it
  looks the same and loads nothing from outside. Tailwind is compiled ahead of time from the kit's own settings.
- **Real data, no samples.** The page's lists start empty and fill from `/api/v1/live/state` (`app/api/live.py`,
  `app/dashboard/command.py`): approvals and posts from the approval desk, hand-offs, the outreach funnel (task D),
  calls with leads (task E), away mode and the brief (task F), autonomy lanes, team and permissions, AI routes and
  the event feed. Calls, away mode and the brief appear in Operations as cards in the kit's style.
- **Live updates.** Every published event and queued message moves a pulse; `/api/v1/live/events` (server-sent
  events) says "changed" and the page fetches again. It does not redraw while someone is typing, a panel is open or
  A.R.T.H.U.R. is speaking. The classic dashboard listens too and swaps its lists in place.
- **The kit's buttons act through existing paths.** Approve/reject/changes and post edits go through the desk's
  own per-item permission; talking, "propose times", away mode, pause/resume and vetoes go through the dispatcher
  (the same as Telegram); the autonomy switches can always take a lane back but can only hand one over by approving
  the offer A.R.T.H.U.R. makes after 10 clean approvals (ADR-0005); team roles need `people.manage`.
- **Changes to the kit's code are only what it needed to run**: shims for its names (`verify_session`, `csrf_for`,
  `state.executor`, `desk.approve`, ...), its "posts.approve" mapped to the real permissions, and a fix to its voice
  socket (`create_task` on a future).

## Kept as the kit has them, but needing the founder's decision

- **Gaze face sign-in and passkeys.** They run in the browser only; the face vector stays in that browser's storage
  and never reaches the server. They don't sign anyone in: the session is still the one-time chat link, and
  "switch user" can't act as someone else. A face template is biometric data.
- **Kokoro / Chatterbox / Piper voice engines** (`app/voice/kokoro_tts.py`, `chatterbox_tts.py`). The files are in,
  but nothing calls them: the voice picker still speaks with the browser's voice. Wiring them would call a local
  model outside the router, which CLAUDE.md forbids, so they would first need a router route.
- **Hands-free** uses the browser's speech service (Google in Chrome), as in ADR-0007.

## Consequences

- One long-lived connection per open page (ends after 30 minutes and reconnects).
- After changing the page, rebuild `vendor/tailwind.css` (command in `vendor/tailwind.config.js`).

## Visual redesign (5 Dec 2026)

Dhruva's redesign directive plus the unslop method (Damir Sokolovsky, CC BY 4.0) replaced the kit's look and kept its behaviour.
One neutral ramp (#090A10 / #0D0E16 / #12131C), red (#FF303B, #C82335) only for the selection, the core and real alarms,
hairlines instead of boxed cards (`.hud-card` is now an open section), one framed module (`.hud-frame`, the Arthur core),
Inter for interface text, JetBrains Mono for telemetry, Rajdhani for buttons, Orbitron only for the wordmark.
Sidebar is narrower (w-48); Talk to Arthur is a command strip in the footer. Every id, handler and data path is unchanged.
