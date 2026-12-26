# ADR-0014: Arthur as an always-on desktop app, and the phone as close as it allows

Date: 6 Dec 2026. Status: proposed (the founder asked for Arthur as a real app with the wake system always running
in the background; they merge).

## Context

Until now only the command center page listened for "Arthur", through the browser's speech recognition, so nothing
heard the founder once the tab was closed. The founder works on a Windows PC (installs on D:) and wants a desktop
assistant: tray icon, start at sign-in, low-CPU listening, a small notch-style pop-up when woken (kit look, dark red),
one click to the command center, an obvious microphone switch, and confidence checked before Arthur acts.

## Decision

- **Two parts.** A Python **wake service** (`app/desktop/service.py`) holds the microphone, and an **Electron tray
  app** (`desktop/`) shows the notch, the tray and the command center window.
  - *Why Python for listening*: the wake engines (openWakeWord, Vosk, speech-to-text through the router) are Python,
    the repo is Python, and Chromium's speech recognition does not work inside Electron (it needs Google's key).
  - *Why Electron over Tauri*: Tauri needs the Rust toolchain and Visual Studio build tools on the PC to build; Electron
    needs only Node, installs with one `npm install`, and is the same Chromium as the command center, so the kit page,
    passkeys and face sign-in behave as in Chrome/Edge. Cost: about 250 MB on D: and ~100 MB of RAM while open.
- **Wake detection belongs to the voice work** (`app/voice/wake_engine.py`: `create_detector`, `WakeHit`, `WakeGate`).
  `app/desktop/wake_api.py` is the only place the desktop meets it. Until that lands it uses a local gate with the
  same rules and an offline Vosk detector restricted to the wake word.
- **Confidence before acting.** Every hit goes through the gate: at or above `act_at` (0.80) Arthur wakes; between
  `confirm_at` (0.55) and `act_at` the notch asks "Did you call me?" with Yes/No and a second hit within 2 s also
  counts; below that nothing happens. Hits are ignored while Arthur is speaking (his own voice from the speakers).
  The last score is shown in the service status for tuning.
- **Low CPU idle.** An energy gate with a running noise floor decides when someone is speaking; the wake engine only
  runs during a phrase. The service runs at below-normal priority.
- **Privacy switch.** Tray menu, the notch's MIC button and Ctrl+Alt+M. Off *closes the microphone device* (the
  Windows mic indicator goes away), survives restarts, and the tray icon turns grey with a slash. Audio stays in
  memory; a command is handed to the tray app once and then forgotten.
- **What happens on wake.** The service records the command (the same breath as the name, or the next phrase within
  6 s). The notch, a page served by the app at `/api/v1/desktop/notch`, sends it to `/dashboard/talk/voice` (router
  transcription, then the Dispatcher) and speaks the reply through `/api/v1/live/voice/speak` or the system voice. So
  the gate, router and permission checks are the existing ones. Ctrl+Alt+A is push-to-talk without the wake word.
- **The local API** (127.0.0.1:8765) requires a per-launch token in a header, so web pages can't reach it. The
  notch's bridge (`preload.js`) exposes six calls, and the main process answers only the app's own page.
- **Setup.** `scripts/desktop/Install-Arthur.cmd` (double-click): Python packages into `.venv`, the Vosk model into
  `models/`, Node (winget) and Electron into `desktop/node_modules`, caches in `.cache/`, settings in
  `desktop/arthur-desktop.json`, a Start menu shortcut, a microphone permission check. The app adds itself to
  sign-in (a tray checkbox). `npm run dist` can build an NSIS installer later.
- **Phone.** A phone stops every web page's microphone when the screen is off or the app is in the background, so
  always-on listening is not possible there. As close as it allows: the screen stays on while the mic is armed
  (Screen Wake Lock), listening resumes when the app comes back, the home-screen icon shows approvals waiting
  (App Badging), and long-pressing the icon offers "Talk to Arthur" and "Approvals" (manifest shortcuts).

## Consequences

- The command center opened inside the app still loads its own browser wake code, which can't run in Electron: the
  desktop wake service is the listener there.
- Real-microphone tuning (thresholds, noise floor) needs the founder's PC; the score log helps.
- When the voice thread's engine lands, nothing changes here unless its names differ from the interface above.
