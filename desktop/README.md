# Arthur on your computer

An app in the Windows tray or the Mac menu bar that keeps Arthur listening in the background (ADR-0014, ADR-0030).

**Mac, the simple way:** `Arthur.dmg` (see "Arthur on a Mac, as an app" in `docs/runbook.md`). Built by
`scripts/desktop/build-mac-dmg.sh`.

**Install from this repository:** Windows: double-click `scripts\desktop\Install-Arthur.cmd`. Mac: double-click
`scripts/desktop/Install-Arthur.command` (or `bash scripts/desktop/setup-arthur-mac.sh`). Run it again any time to update.

- Say **"Arthur"** (or "Arthur, what's waiting for me?"). The notch drops from the top of the screen.
- Not sure it heard its name? It asks **"Did you call me?"**. Click Yes, or say "Arthur" again.
- **Ctrl+Alt+A**: talk without the wake word. **Ctrl+Alt+M**: microphone on/off. Esc hides the notch.
  On a Mac: **Control+Option+A** and **Control+Option+M**.
- Tray icon: red = listening, grey with a slash = microphone off, amber = no wake engine yet (hotkey still works).
- Right-click the tray icon (on a Mac, click it) for the command center, the mic switch, start-at-sign-in and logs.

Settings: `desktop\arthur-desktop.json` (made on first run). `wake.act_at` and `wake.confirm_at` set how sure
Arthur must be. Logs: tray menu, "Open logs folder".

On a Mac, sign in to Arthur with your password in the app; Touch ID passkeys need a browser such as Safari or Chrome.

**The same Arthur as your other computer:** choose "Connect to an Arthur on another computer" in the menu and paste its
address (`python -m tools.share_home` there prints it). See "Your phone, Mac and PC" in `docs/runbook.md`.

Arthur on the server: the same menu item, or set `aosUrl` to the server's https address (or the environment variable `ARTHUR_SERVER_URL`,
which wins). The app then only shows Arthur and never starts a second copy on this PC. It starts the local server
only when `startServer` is true and `aosUrl` is this PC (`http://127.0.0.1:8000`, the default).

Developers: `npm test` here (logic), `python -m unittest tests.test_desktop_wake tests.test_desktop_app`, and
`node tests/e2e/notch_flow.js` against `python -m tests.e2e.notch_preview 8790 /tmp/notch-cookie`.
