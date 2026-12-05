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
  transcribes through the router. Replies are spoken by the voice chosen in Voice & Autonomy: Chatterbox or Kokoro
  on the founder's PC through the router (`/api/v1/live/voice/speak`), or the phone's own voice, which is also the
  fallback when the local one is not running (the page says so). The choice is saved per person
  (`/api/v1/live/prefs`, shared with the command center). The design's Piper entry is left out: no Piper route
  exists. A new approval shows as a card in the chat.
- **Signing in.** The same `dashboard` link from the PA. `/dashboard/login?next=mobile` returns to the app (only that
  fixed page). Signed out, the app shows a page to paste the link, which an installed app on an iPhone needs.
- **Waiting on the accounts work**: "Gaze / login" (face sign-in and passkeys) and "Switch" on Team will use the
  shared sign-in API from the accounts thread (`/login`, `/api/v1/auth`). Until then they say so, and "Switch"
  never changes who you are: that comes from your sign-in, never from the page.

## Consequences

- Rebuild `tailwind.mobile.css` when the page gains classes (command in `tailwind.mobile.config.js`).
- `tests/test_mobile.py` covers serving, sign-in, install files and the wake code; `tests/e2e/mobile_flow.js` drives
  the app at phone size against the demo (talk, voice, approve, reject, away mode, kill switch).
