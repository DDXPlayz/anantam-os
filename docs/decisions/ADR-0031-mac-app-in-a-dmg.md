# ADR-0031: Arthur as one Mac app in a disk image

Date: 1 Jan 2027. Status: proposed (the founder asked for "an actual app, with a simple installer dmg" and accepts the
unknown developer warning for now; they merge). Extends ADR-0030, whose setup from the repo folder stays for developers
and for Intel Macs, which can only connect.

## Decision

1. **Everything inside.** `scripts/desktop/build-mac-dmg.sh` puts Electron, this commit's code, a relocatable Python
   (python-build-standalone, pinned by SHA-256), the packages, the wake word model and the face models into `Arthur.app`.
   Nothing else has to be installed. Apple silicon and macOS 14 or newer, because some packages need them.
2. **Nothing is written inside the app.** Data, `.env`, settings and the photo library are in
   `~/Library/Application Support/Arthur/home`, so a new version replaces the app and touches no data. Python files are
   compiled when building. A change inside would also break the signature.
3. **Set-up in a window** (`desktop/setup.html`): name, optional AI keys, then the normal one-time sign-in link opens. The
   same window later changes keys, makes a new founder sign-in, and packs or brings in data (ADR-0030). It can change
   a fixed list of settings and is told that a secret is set, never its value. Keys never pass through the server.
4. **No Apple account.** The app is signed ad hoc, so macOS blocks the first opening until the person chooses "Open
   Anyway". The signature's requirement names the app's id instead of the exact build, meant to let macOS keep the
   microphone permission across versions. The cost: another program on that Mac could claim the same id and that
   permission. A paid Apple account with notarization would remove both points.
5. **Built and tried in CI on a real Mac**: installed from the image, set up from nothing, signed in, quit, started again.
   After a merge to main the image is published as the repository's "Arthur for Mac" release. It holds only what is
   already public in the repository plus open-source packages.

## Consequences

- No automatic update: the menu's "Get the newest Arthur" opens the download page.
- Claude Code is not inside. Installed and signed in on the Mac, Arthur finds it.
- A Mac set up from the repo folder keeps its data there. Pack it there, then "Bring packed data in".
