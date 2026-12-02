# ADR-0007: Talking to A.R.T.H.U.R. on the dashboard

Date: 2 Dec 2026. Status: accepted (the founder asked for it); the hands-free privacy point is theirs to confirm.

## Decision

- The dashboard has a conversation panel (`app/dashboard/talk.py`, `talk_ui.py`). The signed-in person is the
  sender, using their own chat identity. Every message goes through the same dispatcher as Telegram, on the same
  worker thread. Every POST carries the CSRF token; text and recordings are rate limited and size limited.
- **Record a message** sends the recording to our server, which transcribes it through the router as
  confidential data (Groq Whisper).
- **Hands-free** uses the browser's Web Speech API and speaks replies with the browser's voice. It is off until
  pressed, and wakes on "Arthur". In Chrome, the audio for recognition is **sent to Google**, outside the router
  and its data classes. The panel says so beside the button.
- The voice review reads one waiting item at a time. "Approved", "reject", "skip" and "rework: note" act only on
  that item, only when they are the whole utterance, and only with the person's own permissions.
- An email batch is never approved by voice: every email is read on screen. Standing approvals (mandates,
  autonomy), campaigns, pipelines and founder-only items are read back and need a second word, "confirm".

## Consequences

- Hands-free must not be used to talk about children or private partner details. If the founder doesn't accept
  the Google route at all, remove the button; recording still works.
- Browsers allow the microphone only on `localhost` or HTTPS, so on the server this needs the domain.
- Speech recognition and speech output have not been tested with a real microphone yet.
