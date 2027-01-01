r"""Let your phone and other computers reach the Arthur on this computer, privately (ADR-0030).

    python -m tools.share_home            share it and show the address
    python -m tools.share_home stop       stop sharing

Uses Tailscale (free for personal use; install it and sign in on every device with the same account). `tailscale
serve` gives this computer an https address that only your own Tailscale devices can open: nothing is on the public
internet, Arthur still listens on this computer only, and everyone still signs in to Arthur. https is what lets a
phone or another computer use the microphone and passkeys.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx

from app.envfile import load_env_file

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = Path(os.environ.get("ARTHUR_DESKTOP_CONFIG") or ROOT / "desktop" / "arthur-desktop.json")
KNOWN = ("/Applications/Tailscale.app/Contents/MacOS/Tailscale", r"C:\Program Files\Tailscale\tailscale.exe",
         "/opt/homebrew/bin/tailscale", "/usr/local/bin/tailscale")
LINK = re.compile(r"https://login\.tailscale\.com/\S+")


class Problem(RuntimeError):
    pass


def find_cli() -> str:
    hit = shutil.which("tailscale") or next((p for p in KNOWN if Path(p).is_file()), None)
    if not hit:
        raise Problem("Tailscale isn't installed here. Get it from https://tailscale.com/download, sign in, "
                      "then run this again.")
    return hit


def run(cli: str, *args: str, timeout: float = 30) -> str:
    # The Mac app's own binary acts as the command line tool only with this set.
    env = dict(os.environ, TAILSCALE_BE_CLI="1")
    try:
        r = subprocess.run([cli, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",  # noqa: S603
                           timeout=timeout, env=env)
    except subprocess.TimeoutExpired as exc:      # serve waits while https is still off for the account
        parts = (exc.stdout or "", exc.stderr or "")
        said = "".join(s.decode(errors="replace") if isinstance(s, bytes) else s for s in parts)
        link = LINK.search(said)
        if link:
            raise Problem(f"Tailscale needs https switched on once for your account. Open {link.group(0)} , allow it, "
                          "then run this again.") from None
        raise Problem("Tailscale didn't answer. Open its app, check it is connected, and try again.") from None
    if r.returncode != 0:
        link = LINK.search(r.stdout + r.stderr)
        raise Problem(f"Tailscale said: {(r.stderr or r.stdout).strip()[:300]}"
                      + (f"\nOpen {link.group(0)} and try again." if link else ""))
    return r.stdout


def name_of(status: str) -> str:
    """This computer's own name in the private network, e.g. my-pc.tail1234.ts.net."""
    try:
        d = json.loads(status)
    except ValueError:
        raise Problem("Tailscale gave no status. Open the app and sign in first.") from None
    if d.get("BackendState") != "Running":
        raise Problem("Tailscale is installed but not connected. Open it, sign in, then run this again.")
    name = str((d.get("Self") or {}).get("DNSName") or "").rstrip(".")
    if not name.endswith(".ts.net"):
        raise Problem("This computer has no Tailscale name. Turn MagicDNS on: https://login.tailscale.com/admin/dns")
    return name


def remember(changes: dict, path: Path = SETTINGS) -> bool:
    """The tray app reads these: the address to copy, and staying awake while this computer runs Arthur."""
    if not path.is_file():
        return False
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    data.update(changes)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)
    return True


def answers(url: str, tries: int = 8, wait: float = 5.0) -> bool:
    """Does Arthur answer at the new address? The first certificate can take up to a minute."""
    for i in range(tries):
        try:
            if isinstance(httpx.get(url + "/health", timeout=15).json().get("ok"), bool):
                return True
        except (httpx.HTTPError, ValueError, AttributeError):
            pass
        if i + 1 < tries:
            time.sleep(wait)
    return False


def share(port: int, *, say=print) -> str:
    cli = find_cli()
    url = f"https://{name_of(run(cli, 'status', '--json'))}"
    run(cli, "serve", "--bg", str(port))
    tray = remember({"shareUrl": url, "keepAwake": True})
    public = (os.environ.get("PUBLIC_BASE_URL") or "").rstrip("/")
    if public and public != url:
        say(f"Note: PUBLIC_BASE_URL is {public}, so signing in works at that address only.")
    if not answers(url):
        say(f"Shared at {url}, but Arthur doesn't answer there yet. Is Arthur running on this computer?")
    else:
        say(f"Arthur is shared with your own devices at {url}")
    say(f"Phone: install Tailscale, sign in with the same account, open {url}/mobile and add it to the home screen.")
    say("Another computer: install Tailscale there too, then in Arthur's menu choose \"Connect to an Arthur on another "
        f"computer\" and paste {url}")
    say("Keep this computer on and plugged in." + (" Arthur stops it from sleeping while it runs." if tray else ""))
    return url


def stop(*, say=print) -> None:
    run(find_cli(), "serve", "--https=443", "off")
    remember({"shareUrl": "", "keepAwake": False})
    say("Not shared any more. Only this computer can open Arthur.")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv not in ([], ["stop"]):
        print(__doc__)
        return 1
    load_env_file()
    try:
        stop() if argv else share(int(os.environ.get("AOS_PORT") or "8000"))
    except Problem as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
