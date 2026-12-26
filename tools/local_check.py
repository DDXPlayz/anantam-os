r"""Smoke test for a local run on the founder's PC. Prints PASS / WARN / FAIL lines; never prints a key's value.

    .venv\Scripts\python -m tools.local_check           set-up checks, plus the running server if one is up
    .venv\Scripts\python -m tools.local_check --full    also plays the morning script on a private copy
    .venv\Scripts\python -m tools.local_check --ai      also one tiny real call per AI provider (app.router.check)

--full builds a second copy of the system in this process, with throwaway databases in a temporary folder, a
throwaway founder account and every outgoing account removed from its environment (Telegram, WhatsApp,
Instagram, Facebook, YouTube, Buffer, email). It signs in, then says the founder's script to /dashboard/talk.
Your real data\aos.db and your accounts are not touched. AI calls go to the providers in .env, as in a real run.

Exit code 0 when nothing failed. WARN lines are things that are off on purpose or optional.
"""
from __future__ import annotations

import argparse
import importlib
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

AI_KEYS = ["GROQ_API_KEY", "GEMINI_API_KEY", "CLOUDFLARE_API_TOKEN", "OPENROUTER_API_KEY", "CEREBRAS_API_KEY",
           "MISTRAL_API_KEY", "FREELLMAPI_URL", "CORE_CPU_URL", "WORKER_URL"]
# Anything that can reach a real person or a real account. Off for the local test.
OUTGOING = {
    "Telegram": ["TELEGRAM_BOT_TOKEN"],
    "WhatsApp": ["WHATSAPP_TOKEN", "WHATSAPP_PHONE_NUMBER_ID"],
    "Instagram": ["IG_ACCESS_TOKEN", "IG_USER_ID"],
    "Facebook Page": ["FB_PAGE_TOKEN", "FB_PAGE_ID"],
    "YouTube": ["YOUTUBE_REFRESH_TOKEN", "YOUTUBE_CLIENT_SECRET"],
    "Buffer": ["BUFFER_API_KEY"],
    "Outreach email": ["OUTREACH_APP_PASSWORD", "OUTREACH_EMAIL", "OUTREACH_SMTP_HOST", "OUTREACH_IMAP_HOST",
                       "OUTREACH_MAILBOXES"],
}
PACKAGES = ["fastapi", "uvicorn", "httpx", "PIL", "webauthn", "cv2"]
SCRIPT = ["Arthur, good morning", "What's my review?", "How is sponsorship going? How many leads?",
          "Draft a post about Saturday's robotics session", "I'm away until Sunday", "I'm back"]

results: list[tuple[str, str, str]] = []


def say(level: str, what: str, detail: str = "") -> None:
    results.append((level, what, detail))
    print(f"[{level:4}] {what}" + (f": {detail}" if detail else ""), flush=True)


def pairs(raw: str | None) -> dict[str, str]:
    out = {}
    for item in (raw or "").split(","):
        if "=" in item:
            k, v = item.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def read_env(path: Path) -> dict[str, str]:
    from app.envfile import load_env_file
    env: dict[str, str] = {}
    load_env_file(str(path), env)
    return {k: v for k, v in env.items() if v.strip()}


# -- set-up ------------------------------------------------------------------------------------------------------
def check_setup(env: dict[str, str]) -> str | None:
    v = sys.version_info
    say("PASS" if v >= (3, 11) else "FAIL", "Python", f"{v.major}.{v.minor}")
    for name in PACKAGES:
        try:
            importlib.import_module(name)
            say("PASS", f"package {name}")
        except Exception as exc:  # noqa: BLE001 - any import failure is the finding
            level = "WARN" if name == "cv2" else "FAIL"
            say(level, f"package {name}",
                f"{type(exc).__name__} (run: .venv\\Scripts\\pip install -r requirements.txt)")

    if not env:
        say("FAIL", ".env", "missing or empty: copy .env.example to .env and fill in the AI keys")
        return None
    say("PASS", ".env found")
    ai = [k for k in AI_KEYS if env.get(k)]
    say("PASS" if ai else "FAIL", "AI providers with a key or address", ", ".join(ai) or "none")
    if env.get("CLOUDFLARE_API_TOKEN") and not env.get("CLOUDFLARE_ACCOUNT_ID"):
        say("WARN", "Cloudflare", "CLOUDFLARE_ACCOUNT_ID is empty, so the Cloudflare routes stay off")
    if env.get("ANTHROPIC_API_KEY"):
        say("FAIL", "ANTHROPIC_API_KEY is set", "remove it: paid API routes are not allowed")
    secret = env.get("DASHBOARD_SECRET", "")
    say("PASS" if len(secret) >= 16 else "FAIL", "DASHBOARD_SECRET",
        "set" if len(secret) >= 16 else "needs a random value of 16+ characters, or the dashboard stays closed")

    roles = pairs(env.get("TEAM_ROLES"))
    founder = next((p for p, r in roles.items() if r == "founder"), None)
    say("PASS" if founder else "FAIL", "Founder in TEAM_ROLES",
        founder or "add a line like TEAM_ROLES=dhruva=founder")
    if founder:
        team = pairs(env.get("TEAM_IDS"))
        key = f"dashboard:{founder}"
        ok = team.get(key) == founder
        say("PASS" if ok else "FAIL", "Founder can talk on the dashboard",
            "yes" if ok else f"add {key}={founder} to TEAM_IDS (comma-separated), or Arthur answers "
                             "\"I don't have you on the team list\"")

    for name, keys in OUTGOING.items():
        on = [k for k in keys if env.get(k)]
        say("WARN" if on else "PASS", f"{name} account", f"set ({', '.join(on)}): it can send for real" if on
            else "not connected (as planned for the local test)")
    say("PASS", "Claude lane", "jobs wait for tools\\run_lane.ps1 (uses your Claude plan); free models cover "
                               "drafts meanwhile")

    db = Path(env.get("AOS_DB_PATH") or os.path.join("data", "aos.db"))
    ident = Path(env.get("IDENTITY_DB_PATH") or db.with_name("identity.sqlite"))
    if ident.exists() and founder:
        import sqlite3
        con = sqlite3.connect(ident)
        try:
            row = con.execute("SELECT status FROM accounts WHERE id=?", (founder,)).fetchone()
        except sqlite3.Error:
            row = None
        finally:
            con.close()
        say("PASS" if row else "FAIL", "Founder sign-in account",
            f"{founder} ({row[0]})" if row else f"run: python -m app.identity.admin founder {founder} \"Name\"")
    else:
        say("FAIL", "Founder sign-in account", "none yet: run the set-up step in the test script")

    face_dir = Path(os.environ.get("FACE_MODEL_DIR", "models/face"))
    has_face = face_dir.exists() and any(face_dir.glob("*.onnx"))
    say("PASS" if has_face else "WARN", "Face sign-in models",
        "installed" if has_face else "not installed (optional): python -m app.identity.face_models")
    say("PASS" if shutil.which("node") else "WARN", "Node.js", "found" if shutil.which("node")
        else "not found (only the browser voice tests need it)")
    from app.router.adapters import whisper_port_clash
    if whisper_port_clash(env):
        say("FAIL", "Whisper address", "WHISPER_URL points at Arthur's own port. In .env change it to "
                                       "http://127.0.0.1:8001, then run scripts\\voice\\start-voices.ps1 again")
    elif not env.get("WHISPER_URL"):
        local = env.get("VOICE_NOTES_LOCAL") == "1"
        say("FAIL" if local else "WARN", "Whisper ears", "WHISPER_URL not set: " + (
            "VOICE_NOTES_LOCAL=1 needs it, so voice notes can't be heard" if local
            else "recordings go to Groq or Cloudflare"))
    else:
        up = port_open(env["WHISPER_URL"])
        say("PASS" if up else "WARN", "Whisper ears", "answering" if up
            else "not running: start scripts\\voice\\start-voices.ps1")
    record = env.get("TRACK_RECORD_PATH")
    if record:
        from app.departments.track_record import TrackRecordError, read
        try:
            facts, held = read(record)
            say("PASS", "Track record file", f"{len(facts)} facts, {len(held)} held back")
        except TrackRecordError as exc:
            say("FAIL", "Track record file", str(exc))
    for name, key in [("Chatterbox voice", "CHATTERBOX_URL"), ("Kokoro voice", "KOKORO_URL")]:
        url = env.get(key)
        if not url:
            say("WARN", name, f"{key} not set: the browser's own voice is used")
        else:
            say("PASS" if port_open(url) else "WARN", name, "answering" if port_open(url)
                else "not running: start scripts\\voice\\start-voices.ps1, or the browser voice is used")
    return founder


def port_open(url: str) -> bool:
    from urllib.parse import urlparse
    u = urlparse(url)
    try:
        with socket.create_connection((u.hostname or "127.0.0.1", u.port or 80), timeout=1.5):
            return True
    except OSError:
        return False


# -- the running server --------------------------------------------------------------------------------------
def check_server(env: dict[str, str]) -> None:
    port = env.get("AOS_PORT") or os.environ.get("AOS_PORT", "8000")
    base = f"http://127.0.0.1:{port}"
    if not port_open(base):
        say("WARN", "Server", f"nothing on {base}: start it with .venv\\Scripts\\python -m app.run, then run "
                              "this again")
        return
    # Signed out, a working page answers 200 (public) or 401 (asks for sign-in). 404 or 500 means broken.
    for path, ok in [("/health", {200}), ("/login", {200}), ("/login/auth-kit.js", {200}),
                     ("/api/v1/ui", {200, 401, 303, 307}), ("/api/v1/mobile/", {200, 401, 303, 307}),
                     ("/api/v1/live/state", {401}), ("/api/v1/auth/status", {200})]:
        try:
            code = urllib.request.urlopen(base + path, timeout=5).status  # noqa: S310 - fixed http://127.0.0.1
        except urllib.error.HTTPError as exc:
            code = exc.code
        except OSError as exc:
            say("FAIL", f"Server {path}", type(exc).__name__)
            continue
        say("PASS" if code in ok else "FAIL", f"Server {path}", str(code))


# -- the founder's script on a private copy ------------------------------------------------------------------
def check_full(env: dict[str, str]) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="aos-check-"))
    keep = {k: v for k, v in env.items()
            if not any(k in keys for keys in OUTGOING.values()) and not k.startswith(("TEAM_", "AOS_", "IDENTITY_"))}
    private = dict(keep, TEAM_IDS="dashboard:checker=checker", TEAM_ROLES="checker=founder",
                   AOS_DB_PATH=str(tmp / "aos.db"), IDENTITY_DB_PATH=str(tmp / "identity.sqlite"),
                   AOS_SCHEDULER="0", TELEGRAM_MODE="off",
                   DASHBOARD_SECRET=env.get("DASHBOARD_SECRET") or "local-check-secret-0123456789")
    for keys in OUTGOING.values():
        for k in keys:
            os.environ.pop(k, None)
    os.environ.update(private)
    try:
        from fastapi.testclient import TestClient

        from app.api.main import create_app
        from app.identity.service import Identity
        from app.identity.store import Store
        code = Identity(Store(private["IDENTITY_DB_PATH"])).founder_setup("checker", "Local Check")
        app = create_app()
        with TestClient(app, base_url="http://127.0.0.1") as c:
            r = c.post("/api/v1/auth/invite/accept", json={"code": code, "password": "Local-Check-Passw0rd-77"})
            if r.status_code != 200:
                say("FAIL", "Sign in (private copy)", f"{r.status_code} {r.text[:120]}")
                return
            csrf = r.json()["csrf"]
            say("PASS", "Sign in (private copy)")
            for page in ["/api/v1/ui", "/api/v1/mobile/", "/dashboard", "/api/v1/live/state"]:
                code_ = c.get(page).status_code
                say("PASS" if code_ == 200 else "FAIL", f"Signed-in page {page}", str(code_))
            for line in SCRIPT:
                r = c.post("/dashboard/talk", json={"text": line}, headers={"X-CSRF": csrf})
                msgs = r.json().get("messages", []) if r.status_code == 200 else []
                first = (msgs[0] if msgs else r.text).replace("\n", " ")[:110]
                bad = r.status_code != 200 or not msgs or "team list" in first
                no_ai = "no AI route" in first or "can't think" in first
                say("FAIL" if bad else "WARN" if no_ai else "PASS", f"Says \"{line}\"",
                    ("AI did not answer, template reply: " if no_ai else "") + first)
            state = c.get("/api/v1/live/state").json()
            live = [x["name"] for x in state.get("routes", []) if x.get("available")]
            say("PASS" if live else "WARN", "AI routes the system sees as live", ", ".join(live) or "none")
    except Exception as exc:  # noqa: BLE001 - report, don't crash the checker
        say("FAIL", "Private copy", f"{type(exc).__name__}: {exc}"[:200])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--full", action="store_true", help="also play the morning script on a private copy")
    p.add_argument("--ai", action="store_true", help="also one tiny real call per AI provider")
    p.add_argument("--env", default=os.environ.get("AOS_ENV_FILE", ".env"))
    a = p.parse_args(argv)
    env = read_env(Path(a.env)) if Path(a.env).exists() else {}
    print("Anantam OS local check (values of keys are never shown)\n")
    check_setup(env)
    check_server(env)
    if a.ai:
        print("\nAI providers (one tiny real call each):", flush=True)
        rc = subprocess.call([sys.executable, "-m", "app.router.check"])  # noqa: S603 - our own module
        say("PASS" if rc == 0 else "WARN", "app.router.check", f"exit {rc}: see the table above")
    if a.full:
        print("\nPrivate copy: the founder's script, nothing leaves this PC except AI calls:", flush=True)
        check_full(env)
    fails = [r for r in results if r[0] == "FAIL"]
    warns = [r for r in results if r[0] == "WARN"]
    print(f"\n{len(results) - len(fails) - len(warns)} passed, {len(warns)} warnings, {len(fails)} failed.")
    if fails:
        print("Fix the FAIL lines first; each says how.")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
