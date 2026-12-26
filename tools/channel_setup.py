r"""Switch on Telegram (and check WhatsApp) with only the tokens. Nothing here sends a message to anyone.

    .venv\Scripts\python -m tools.channel_setup check       which channels are ready, from .env (read-only calls)
    .venv\Scripts\python -m tools.channel_setup telegram    link your Telegram account as the founder:
                                                             message your bot within 3 minutes and it writes
                                                             TEAM_IDS, TEAM_ROLES and TELEGRAM_MODE into .env

Tokens are read from .env and never printed. Restart Anantam OS afterwards (python -m app.run).
"""
from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path

import httpx

from app.envfile import load_env_file

GRAPH = "https://graph.facebook.com/v21.0"


def telegram_bot(token: str, http: httpx.Client) -> str | None:
    """The bot's @username if the token works."""
    try:
        r = http.get(f"https://api.telegram.org/bot{token}/getMe")
    except httpx.HTTPError:
        return None
    if r.status_code != 200 or not r.json().get("ok"):
        return None
    return "@" + r.json()["result"].get("username", "?")


def whatsapp_number(token: str, phone_id: str, http: httpx.Client) -> str | None:
    """The business number's display name if the token and phone number id work (a read, no message)."""
    try:
        r = http.get(f"{GRAPH}/{phone_id}", params={"fields": "display_phone_number,verified_name"},
                     headers={"Authorization": f"Bearer {token}"})
    except httpx.HTTPError:
        return None
    if r.status_code != 200:
        return None
    d = r.json()
    return f"{d.get('verified_name', '?')} ({d.get('display_phone_number', '?')})"


def check(env: dict[str, str], http: httpx.Client) -> list[str]:
    out = []
    token = env.get("TELEGRAM_BOT_TOKEN", "")
    if not token:
        out.append("Telegram: no TELEGRAM_BOT_TOKEN yet (BotFather: /newbot, then paste the token into .env).")
    else:
        bot = telegram_bot(token, http)
        mode = env.get("TELEGRAM_MODE", "polling")
        out.append(f"Telegram: token works for {bot}; mode {mode}." if bot else
                   "Telegram: the token was refused. Copy it again from BotFather.")
        if bot and mode == "webhook" and not (env.get("TELEGRAM_WEBHOOK_SECRET")
                                              and env.get("PUBLIC_BASE_URL", "").startswith("https://")):
            out.append("Telegram: webhook mode needs TELEGRAM_WEBHOOK_SECRET and an https PUBLIC_BASE_URL; "
                       "use TELEGRAM_MODE=polling until the domain is ready.")
    team = env.get("TEAM_IDS", "")
    out.append(f"Team: {len([t for t in team.split(',') if '=' in t])} chat id(s) linked." if team else
               "Team: nobody linked yet. Run: python -m tools.channel_setup telegram")
    wa = [k for k in ("WHATSAPP_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_VERIFY_TOKEN", "WHATSAPP_APP_SECRET")
          if not env.get(k)]
    if len(wa) == 4:
        out.append("WhatsApp: not set up (optional; needs a Meta app and a number, runbook stage 7).")
    elif wa:
        out.append("WhatsApp: missing " + ", ".join(wa) + ".")
    else:
        name = whatsapp_number(env["WHATSAPP_TOKEN"], env["WHATSAPP_PHONE_NUMBER_ID"], http)
        out.append(f"WhatsApp: token works for {name}." if name else
                   "WhatsApp: Meta refused the token or phone number id.")
        if not env.get("WHATSAPP_NUDGE_TEMPLATE"):
            out.append("WhatsApp: add WHATSAPP_NUDGE_TEMPLATE (an approved utility template) so messages "
                       "waiting outside the 24-hour window still reach you.")
        if not env.get("PUBLIC_BASE_URL", "").startswith("https://"):
            out.append("WhatsApp: incoming messages need the server's https address (PUBLIC_BASE_URL).")
    return out


def wait_for_first_message(token: str, http: httpx.Client, seconds: int = 180,
                           sleep=time.sleep) -> tuple[str, str] | None:
    """(chat id, first name) of the first private message to the bot within the time."""
    http.post(f"https://api.telegram.org/bot{token}/deleteWebhook", json={})
    deadline, offset = time.monotonic() + seconds, None
    while time.monotonic() < deadline:
        body = {"timeout": 20, "allowed_updates": ["message"]} | ({"offset": offset} if offset else {})
        try:
            r = http.post(f"https://api.telegram.org/bot{token}/getUpdates", json=body)
            updates = r.json().get("result", []) if r.status_code == 200 else []
        except (httpx.HTTPError, ValueError):
            updates = []
            sleep(2)
        for u in updates:
            offset = u["update_id"] + 1
            m = u.get("message") or {}
            chat = m.get("chat") or {}
            if chat.get("type") == "private":
                return str(chat["id"]), (m.get("from") or {}).get("first_name", "")
    return None


def write_env(path: Path, values: dict[str, str]) -> None:
    """Set these keys in the env file, keeping every other line (and its secrets) as it is."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    done = set()
    for i, line in enumerate(lines):
        m = re.match(r"^\s*([A-Z0-9_]+)\s*=", line)
        if m and m.group(1) in values:
            lines[i] = f"{m.group(1)}={values[m.group(1)]}"
            done.add(m.group(1))
    lines += [f"{k}={v}" for k, v in values.items() if k not in done]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def link_founder(env: dict[str, str], path: Path, http: httpx.Client, name: str, *, seconds: int = 180,
                 sleep=time.sleep) -> str:
    token = env.get("TELEGRAM_BOT_TOKEN", "")
    bot = telegram_bot(token, http) if token else None
    if not bot:
        return "No working TELEGRAM_BOT_TOKEN in .env. Create the bot with BotFather and paste the token first."
    if env.get("TEAM_IDS"):
        return "TEAM_IDS is already set. To add people later, use invite codes from chat ('new account: ...')."
    print(f"Send any message to {bot} from your own Telegram account now (waiting {seconds // 60} minutes)...")
    got = wait_for_first_message(token, http, seconds, sleep)
    if got is None:
        return "No message arrived. Run this again and message the bot while it waits."
    chat_id, first = got
    person = re.sub(r"[^a-z0-9_]", "", (name or first or "founder").lower()) or "founder"
    write_env(path, {"TEAM_IDS": f"telegram:{chat_id}={person}", "TEAM_ROLES": f"{person}=founder",
                     "TELEGRAM_MODE": env.get("TELEGRAM_MODE") or "polling"})
    return (f"Linked {first or 'you'} as the founder ('{person}'). Restart Anantam OS (python -m app.run) "
            f"and send 'help' to {bot}.")


def main(argv: list[str]) -> int:
    load_env_file()
    env = dict(os.environ)
    http = httpx.Client(timeout=30)
    if argv[:1] == ["telegram"]:
        name = input("Your short name for the system (e.g. dhruva): ").strip()
        print(link_founder(env, Path(os.environ.get("AOS_ENV_FILE") or ".env"), http, name))
        return 0
    if argv[:1] in (["check"], []):
        print("\n".join(check(env, http)))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
