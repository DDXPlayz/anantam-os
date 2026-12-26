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
- **(Settled 23 Dec 2026: Kokoro and Chatterbox now speak through the router's `speak` routes, and the kit's unused
  engine files, `/api/v1/voice/ws`, `/api/v1/events` and `/api/v1/bootstrap` were removed.)**
  **Kokoro / Chatterbox / Piper voice engines** (`app/voice/kokoro_tts.py`, `chatterbox_tts.py`). The files are in,
  but nothing calls them: the voice picker still speaks with the browser's voice. Wiring them would call a local
  model outside the router, which CLAUDE.md forbids, so they would first need a router route.
- **Hands-free** uses the browser's speech service (Google in Chrome), as in ADR-0007.

## Consequences

- One long-lived connection per open page (ends after 30 minutes and reconnects).
- After changing the page, rebuild `vendor/tailwind.css` (command in `vendor/tailwind.config.js`).

## Colours (5 Dec 2026)

A trial redesign (open sections, Inter, new palette) was rejected by Dhruva: he prefers the kit's own fonts and red corner
frames. The kit's look stays; only the colours changed: solid black page, neutral dark greys instead of blue-greys, and a
deeper blood red (#D00018, #FF1F2D, #FF4A4F instead of #E11D38, #FF2A47, #FF6B81), also in the orb.

## Talking to A.R.T.H.U.R. (5 Dec 2026)

- Wake word in the browser: whole words only ("another", "mother", "the author of" no longer wake it); the name works
  at the start or the end ("Arthur, good morning", "good morning, Arthur"); "author"/"other" count only at the start
  or after hey/ok. The name is removed before the text goes to /dashboard/talk.
- Turn-taking: a turn ends after the end-of-speech silence; Talk listens at once (no name needed); after a reply there
  is an 8-second follow-up window; push-to-talk sends on release. Arthur ignores his own voice from the speakers
  (echo filter on what he is saying), and talking over him stops him unless it is only "hmm"/"okay".
- Spoken replies are the first sentences only; the full reply stays on screen.
- A talk request that creates an approval shows the card in the conversation and under the command bar.
- Conversation memory: the conversational model gets the last 6 exchanges per person (in memory only, via the
  router, same INTERNAL sensitivity as before).
- Tests: tests/test_voice_wake.py (the page's own wake logic, run in Node), tests/test_conversation_memory.py, and
  tests/e2e/voice_flow.js (browser, scripted microphone and speaker). A real microphone check is still needed.

## No decorative controls (5 Dec 2026)

- Voice engines are real: Chatterbox and Kokoro run on the founder's PC and are called through the router
  (`speak` capability, local routes, private addresses only, never paid). The page asks /api/v1/live/voice/engines
  which are running and falls back to the browser voice, saying so. Piper was removed from the list (not set up).
- Voice settings (engine, wake word, end-of-speech, expressiveness, preset, browser voice) are saved per person on
  the server (/api/v1/live/prefs, app/dashboard/prefs.py).
- Labels that showed made-up numbers (pre-roll buffer) now show real state (speech-to-text on/off).
- A live refresh no longer resets the orb mid-conversation.
- Sign-in (passkeys, face sign-in, magic links), switching user and invites belong to the accounts thread.
