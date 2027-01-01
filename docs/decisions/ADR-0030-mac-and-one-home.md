# ADR-0030: Arthur on a Mac, and one home for the data on every device

Date: 27 Dec 2026. Status: proposed (the founder asked for full Mac support and for the data to be the same on every
device; they merge). Extends ADR-0014 (desktop app), ADR-0011 (phone) and ADR-0029 (conversation).

## Context

The desktop app, its installer and the notes were Windows-only. Arthur's data is on the computer that runs it, that
server listens on 127.0.0.1 only, and the text of a conversation was kept by each browser tab. So a phone or a second
computer had no simple way in, and the chat differed per screen.

## Decision

1. **One Arthur, many screens. No copying between databases.** One computer (or later the server) is Arthur's home and
   holds the data. Every other device connects to it, so all of them show the same thing at once (the existing
   `/api/v1/live/events` stream). Two synced copies were rejected: both would poll Telegram, send emails and post, which
   breaks "sent once" (ADR-0023), and their append-only ledgers could not be merged honestly.
2. **Private sharing.** `python -m tools.share_home` uses `tailscale serve`: an https address only the founder's own
   Tailscale devices can open. Never Funnel, never the public internet; the server still listens on 127.0.0.1 and
   everyone still signs in. https is needed for the microphone and passkeys on other devices.
3. **The conversation is kept on the server for the screens too** (`app/pa/screen_chat.py`, record kind `screen_chat`, 60
   messages a person). It is separate from Arthur's memory, which is shortened for models; it never goes to a model, and
   an erasure cleans it. A page someone reads is still not kept: other devices see only that it was read.
4. **Moving home** (`tools/move_home.py`): `pack` and `unpack` carry every database, the media and the photo library. The
   old computer then refuses to start Arthur (`moved-away.txt`, exit code 78), so two copies never run. Nothing is
   deleted or overwritten on either side. `.env` is never packed.
5. **Mac app.** The same Electron app and Python wake service. `scripts/desktop/Install-Arthur.command` makes
   `~/Applications/Arthur.app` from Electron under Arthur's own name, signed on that Mac, so macOS asks for the microphone
   for "Arthur". The app loads its code from the repo folder: updating the code doesn't change the app, so the
   permission stays. It starts at sign-in through a LaunchAgent. No Apple developer account is needed, because the app is
   made on the Mac that uses it; giving a ready-made app to others would need one.
6. **The microphone comes back by itself** after sleep or a lost headset (both systems), never while it is switched off.
7. **CI on a real Mac** (`.github/workflows/mac.yml`) runs the setup, starts the app and runs the whole suite.

## Consequences

- Arthur's home must be on for the others to work. The app keeps that computer awake while it shares. The server in the
  runbook's stage 4 removes this limit; nothing here changes when the home moves there.
- An Intel Mac can show and hear for an Arthur elsewhere, but not run it: some packages dropped Intel Macs.
- Passkeys belong to an address. After the address changes, sign in with the password and add a passkey again.
- Not checked by a machine: the macOS microphone question, a real voice on a Mac, and Tailscale between real devices.
