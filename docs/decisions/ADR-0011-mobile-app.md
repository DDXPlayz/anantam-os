# ADR-0011: A.R.T.H.U.R. Mobile, the phone app

Date: 5 Dec 2026. Status: proposed (the founder uploaded the phone design and asked for it to be integrated; they merge).

## Context

The founder uploaded `a_r_t_h_u_r_mobile_anantam_os.html`: a phone-sized design (Core with the orb, Chat, Approvals,
Social, and a Menu with Departments, Operations, Team and Voice & Autonomy, plus an "Arthur anywhere" sheet and a kill
switch). It ran on sample data with a fake reply, and loaded Tailwind, three.js, Lucide and Google Fonts from CDNs.

## Decision

- **The design is the phone app, at `/api/v1/mobile/`** (short address `/mobile`), with its layout, colours, motion
  and copy. Its own palette (#E11D38 / #FF2A47 / #FF6B81) is kept: it is a separate design from the command center.
- **Installable** as a web app: a manifest, icons and a service worker under the same path. The service worker is
  network-first and keeps only an offline notice and an icon, never approvals, drafts or anything about
  participants, so nothing stays on the phone.
- **Nothing from outside sites.** Fonts and scripts come from `app/dashboard/vendor/` (ADR-0009); Tailwind is compiled
  from the design's settings into `tailwind.mobile.css` (`tailwind.mobile.config.js`).
- **The same live backend as the command center** (`/api/v1/live`, ADR-0009): approvals and posts from the desk,
  departments, the outreach funnel and pipelines, hand-offs, calls with leads, away mode and the brief (in
  Operations, as cards in the design's style), autonomy lanes, team, kill switch. Server-sent events keep it live; it
  also refreshes when the phone brings the page back to the front.
- **Talking.** Text goes to `/dashboard/talk` (the dispatcher, as on Telegram). Voice uses the command center's own
  wake-word, echo and barge-in code, unchanged (a test checks they stay identical). Where the browser cannot turn
  speech into text (some iPhones), tapping the core records and sends it to `/dashboard/talk/voice`, which
  transcribes through the router. Replies are spoken with the phone's own voice; a new approval shows as a card in
  the chat.
- **Signing in.** The same `dashboard` link from the PA. `/dashboard/login?next=mobile` returns to the app (only that
  fixed page). Signed out, the app shows a page to paste the link, which an installed app on an iPhone needs.
- **What stays a question for the founder** (built in the UI, not active): the Chatterbox, Kokoro and Piper voice
  choices (they would run speech outside the router, the same open question as on the command center), "Gaze /
  login" face sign-in and passkeys, and "switch operator", which the page refuses: who you are comes from your
  sign-in, never from the page.

## Consequences

- Rebuild `tailwind.mobile.css` when the page gains classes (command in `tailwind.mobile.config.js`).
- `tests/test_mobile.py` covers serving, sign-in, install files and the wake code; `tests/e2e/mobile_flow.js` drives
  the app at phone size against the demo (talk, voice, approve, reject, away mode, kill switch).
