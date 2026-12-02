"""Point Telegram at the server (webhook mode). Run on the server after the domain and HTTPS work:

    .venv/bin/python -m tools.set_webhook          (reads the secret file; prints nothing secret)

Needs TELEGRAM_BOT_TOKEN, TELEGRAM_WEBHOOK_SECRET and PUBLIC_BASE_URL (https). Set TELEGRAM_MODE=webhook too.
"""
from __future__ import annotations

import os
import sys

import httpx

from app.envfile import load_env_file


def set_webhook(env: dict[str, str], client: httpx.Client | None = None) -> str:
    token, secret = env.get("TELEGRAM_BOT_TOKEN"), env.get("TELEGRAM_WEBHOOK_SECRET")
    base = (env.get("PUBLIC_BASE_URL") or "").rstrip("/")
    if not (token and secret and base.startswith("https://")):
        return "Missing TELEGRAM_BOT_TOKEN, TELEGRAM_WEBHOOK_SECRET or an https PUBLIC_BASE_URL."
    http = client or httpx.Client(timeout=20)
    r = http.post(f"https://api.telegram.org/bot{token}/setWebhook",
                  json={"url": f"{base}/webhooks/telegram", "secret_token": secret,
                        "allowed_updates": ["message", "edited_message", "callback_query"],
                        "drop_pending_updates": False})
    if r.status_code != 200 or not r.json().get("ok"):
        return f"Telegram refused the webhook (HTTP {r.status_code}). Check the domain and HTTPS."
    from app.channels.telegram_poll import set_commands
    set_commands(token, http)
    return f"Webhook set: {base}/webhooks/telegram"


if __name__ == "__main__":
    load_env_file()
    msg = set_webhook(dict(os.environ))
    print(msg)
    sys.exit(0 if msg.startswith("Webhook set") else 1)
